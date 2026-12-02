import asyncio
import base64
import os
import sys
import time
import traceback
from collections import deque
from pathlib import Path
from dotenv import load_dotenv

from google import genai
from google.genai.errors import APIError
from google.genai import types
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import Tool as MCPTool
from prompts import SYSTEM_PROMPT

# Muat environment variables dari file .env di direktori ai-orchestrator
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(dotenv_path=BASE_DIR / ".env")

# Path relatif MCP server sesuai spesifikasi proyek
DEFAULT_SERVER_REL_PATH = Path("../cad-engine/src/SolidWorksMcp.Server/bin/Debug/net10.0-windows/solidworks-mcp.exe")
MCP_SERVER_PATH = (BASE_DIR / DEFAULT_SERVER_REL_PATH).resolve()
MODEL_FALLBACK_CHAIN = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
]
MODEL_RPM_LIMITS = {
    "gemini-3.8-flash": 4,
    "gemini-3.6-flash": 4,
    "gemini-3.1-flash-lite": 13,
}
MODEL_CALL_TIMESTAMPS = {
    model: deque[float]() for model in MODEL_FALLBACK_CHAIN
}
FALLBACK_BACKOFF_SECONDS = (8, 15, 25, 30)
EXCLUDED_TOOL_PREFIXES = ("asm_", "drw_", "sim_")

def filter_part_modeling_tools(tools: list[MCPTool]) -> list[MCPTool]:
    return [
        tool
        for tool in tools
        if not tool.name.lower().startswith(EXCLUDED_TOOL_PREFIXES)
    ]


async def generate_with_fallback(
    client: genai.Client,
    contents: list[types.Content],
    config: types.GenerateContentConfig,
) -> types.GenerateContentResponse:
    for retry_index in range(len(FALLBACK_BACKOFF_SECONDS) + 1):
        last_retryable_error: APIError | None = None

        for model_index, model in enumerate(MODEL_FALLBACK_CHAIN):
            timestamps = MODEL_CALL_TIMESTAMPS[model]
            now = time.monotonic()
            while timestamps and now - timestamps[0] >= 60:
                timestamps.popleft()

            next_model = (
                MODEL_FALLBACK_CHAIN[model_index + 1]
                if model_index + 1 < len(MODEL_FALLBACK_CHAIN)
                else None
            )
            if len(timestamps) >= MODEL_RPM_LIMITS[model]:
                if next_model:
                    print(
                        f"[FALLBACK] {model} mencapai batas lokal, "
                        f"beralih ke {next_model}..."
                    )
                else:
                    print(f"[FALLBACK] {model} mencapai batas lokal.")
                continue

            timestamps.append(now)
            print(f"[MODEL] Menggunakan {model}.")
            try:
                return await client.aio.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )
            except APIError as err:
                if err.code not in (503, 429) and err.status not in (
                    "UNAVAILABLE",
                    "RESOURCE_EXHAUSTED",
                ):
                    raise

                last_retryable_error = err
                if next_model:
                    print(
                        f"[FALLBACK] {model} sibuk/limit, "
                        f"beralih ke {next_model}..."
                    )
                else:
                    print(f"[FALLBACK] {model} sibuk/limit.")

        if retry_index == len(FALLBACK_BACKOFF_SECONDS):
            if last_retryable_error:
                raise last_retryable_error
            raise RuntimeError(
                "Semua model Gemini mencapai batas lokal; "
                "gagal setelah seluruh putaran retry."
            )

        delay = FALLBACK_BACKOFF_SECONDS[retry_index]
        print(
            f"[FALLBACK] Semua model sibuk/limit; mencoba ulang "
            f"dalam {delay} detik ({retry_index + 1}/"
            f"{len(FALLBACK_BACKOFF_SECONDS)})."
        )
        await asyncio.sleep(delay)


def validate_mcp_server(path: Path) -> None:
    """Validasi keberadaan binary solidworks-mcp.exe sebelum dijalankan."""
    if not path.is_file():
        print(f"[ERROR] Binary SolidWorks MCP Server tidak ditemukan di:")
        print(f"        {path}")
        print("\nPastikan project cad-engine telah di-build dengan perintah:")
        print("  dotnet build cad-engine/src/SolidWorksMcp.Server/SolidWorksMcp.Server.csproj")
        sys.exit(1)
    print(f"[OK] Server binary ditemukan: {path}")


async def main():
    print("=" * 60)
    print("      S.I.G.E.R. CAD - AI Orchestrator Terminal")
    print("=" * 60)

    # 1. Validasi server binary
    validate_mcp_server(MCP_SERVER_PATH)

    # 2. Periksa Gemini API Key
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key or api_key == "MASUKKAN_API_KEY_AI_STUDIO_DISINI":
        print("\n[PERINGATAN] GEMINI_API_KEY belum disetel dengan benar di file .env!")
        print("Silakan masukkan API key Gemini AI Studio Anda ke file:")
        print(f"  {BASE_DIR / '.env'}\n")

    client = genai.Client(api_key=api_key) if api_key else genai.Client()

    # 3. Konfigurasi parameter stdio server MCP
    server_params = StdioServerParameters(
        command=str(MCP_SERVER_PATH),
        args=[],
        env=os.environ.copy(),
    )

    print(f"[INFO] Menghubungkan ke SolidWorks MCP Server...")

    try:
        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                # Inisialisasi sesi MCP
                await session.initialize()
                tools_resp = await session.list_tools()
                part_tools = filter_part_modeling_tools(tools_resp.tools)
                declarations = [
                    types.FunctionDeclaration(
                        name=tool.name,
                        description=tool.description or "",
                        parameters_json_schema=tool.input_schema,
                    )
                    for tool in part_tools
                ]
                gemini_tools = [
                    types.Tool(function_declarations=declarations)
                ]
                print("[OK] Sesi MCP terhubung dan terinisialisasi.")
                print(
                    f"[OK] {len(declarations)} dari {len(tools_resp.tools)} "
                    "MCP tools dimuat untuk Part Modeling Mode."
                )

                print("\n[SIAP] AI Orchestrator siap menerima instruksi rekayasa CAD.")
                print("       Ketik perintah desain (misal: 'Buat part kubus 50x50x50 mm dengan lubang 20 mm')")
                print("       Ketik 'exit' atau 'quit' untuk keluar.\n")

                # 4. Interactive terminal loop
                history: list[types.Content] = []
                while True:
                    try:
                        user_input = await asyncio.to_thread(input, "CAD-Prompt > ")
                    except (KeyboardInterrupt, EOFError):
                        print("\nKeluar dari sesi.")
                        break

                    cleaned_input = user_input.strip()
                    if not cleaned_input:
                        continue

                    if cleaned_input.lower() in ("exit", "quit", "q"):
                        print("Menutup sesi AI Orchestrator. Sampai jumpa!")
                        break

                    print("\n[AI Orchestrator sedang memproses...]")
                    try:
                        history.append(
                            types.Content(
                                role="user",
                                parts=[types.Part.from_text(text=cleaned_input)],
                            )
                        )
                        for _ in range(30):
                            response = await generate_with_fallback(
                                client=client,
                                contents=history,
                                config=types.GenerateContentConfig(
                                    system_instruction=SYSTEM_PROMPT,
                                    tools=gemini_tools,
                                    temperature=0.2,
                                ),
                            )
                            candidate_content = None
                            if response.candidates:
                                candidate_content = response.candidates[0].content
                                if candidate_content:
                                    history.append(candidate_content)

                            function_calls = response.function_calls or []
                            if not function_calls and candidate_content:
                                function_calls = [
                                    part.function_call
                                    for part in candidate_content.parts or []
                                    if part.function_call
                                ]

                            if not function_calls:
                                if response.text:
                                    print(f"\n[AI Assistant]:\n{response.text}\n")
                                else:
                                    print("\n[AI Assistant]: (Respon kosong)\n")
                                break

                            function_response_parts = []
                            for function_call in function_calls:
                                if not function_call.name:
                                    raise ValueError("Function call Gemini tidak memiliki nama.")
                                function_name = function_call.name
                                print(
                                    f"[CAD-TOOL] memanggil "
                                    f"{function_name}({function_call.args})"
                                )
                                tool_result = await session.call_tool(
                                    function_name,
                                    arguments=dict(function_call.args or {}),
                                )
                                result_text: list[str] = []
                                image_parts: list[types.Part] = []
                                for content_item in tool_result.content:
                                    text = getattr(content_item, "text", None)
                                    if isinstance(text, str):
                                        result_text.append(text)
                                        continue

                                    if getattr(content_item, "type", None) != "image":
                                        continue
                                    image_data = getattr(content_item, "data", None)
                                    mime_type = getattr(content_item, "mime_type", None)
                                    if isinstance(image_data, str) and isinstance(mime_type, str):
                                        image_parts.append(
                                            types.Part.from_bytes(
                                                data=base64.b64decode(image_data),
                                                mime_type=mime_type,
                                            )
                                        )
                                    elif isinstance(image_data, bytes) and isinstance(mime_type, str):
                                        image_parts.append(
                                            types.Part.from_bytes(
                                                data=image_data,
                                                mime_type=mime_type,
                                            )
                                        )

                                function_response_parts.append(
                                    types.Part.from_function_response(
                                        name=function_name,
                                        response={
                                            "result": "\n".join(result_text),
                                            "is_error": tool_result.is_error,
                                        },
                                    )
                                )
                                function_response_parts.extend(image_parts)

                            history.append(
                                types.Content(
                                    role="user",
                                    parts=function_response_parts,
                                )
                            )
                        else:
                            print(
                                "\n[AI Assistant]: Batas 30 iterasi pemanggilan tool "
                                "tercapai untuk perintah ini.\n"
                            )
                    except Exception as err:
                        print(f"\n[Error saat memproses perintah]: {err}\n")
                        traceback.print_exc()

    except Exception as e:
        print(f"\n[FATAL ERROR]: Gagal berkomunikasi dengan MCP Server: {e}")
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nSesi dibatalkan oleh pengguna.")
        sys.exit(0)
