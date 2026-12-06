"""Fresh source -> Luna -> production pipeline -> native reference check.

The reference is opened ONLY after generation. Never injects answers or replays AI
responses. Outputs use a unique directory so prior benchmark artifacts are preserved.
Run from ai-orchestrator: .venv/Scripts/python.exe tools/run_drawing_benchmark.py
    --benchmark ../benchmarks/01_Drawing_13_Bracket --run validation_01
"""
import argparse
import asyncio
import hashlib
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT.parent/'cad-engine'/'tools'))
import server  # Load the same provider configuration as the app; do not print secrets.
import orchestrator
from google.genai import types
from mcp_client import McpClient
from siger_v5.pipeline import execute_v5_cad_turn, _extract_structured_call_from_openai
from siger_v5.tapered_bracket import verify_native_tapered_bracket


class NativeSession:
    def __init__(self,client): self.client=client
    async def call_tool(self,name,arguments=None):
        raw=await asyncio.to_thread(self.client.call_raw,name,arguments or {})
        return SimpleNamespace(is_error=raw.get('isError',False),content=[SimpleNamespace(
            **{**b,'mime_type':b.get('mimeType','image/png')}) for b in raw.get('content',[])])


async def run(args):
    benchmark=Path(args.benchmark).resolve()
    # Source path is an input; reference answers are deliberately not read here.
    source=benchmark/args.source
    out=benchmark/'improvement'/args.run
    out.mkdir(parents=True,exist_ok=False)
    def save(name,value):
        (out/name).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')
    original=orchestrator.generate_openai_completion
    responses=[]
    async def record(**kwargs):
        result=await original(**kwargs)
        name=kwargs['openai_tools'][0]['function']['name']
        responses.append({'tool':name,'response':_extract_structured_call_from_openai(result[0],name)})
        save('responses.json',responses)
        return result
    orchestrator.generate_openai_completion=record
    events=[]
    exe=ROOT.parent/'cad-engine/src/SolidWorksMcp.Server/bin/Release/net10.0-windows/solidworks-mcp.exe'
    started=time.monotonic()
    try:
        with McpClient(str(exe),env={'SWMCP_WRITE_ROOTS':str(out)},timeout=60) as c:
            tool_list=[SimpleNamespace(**t) for t in c.list_tools()]
            history=[types.Content(role='user',parts=[types.Part.from_text(text=(
                'Buat model 3D lengkap dan akurat dari gambar teknik ini. Gunakan ukuran gambar aktif. '
                'Simpan ke folder proyek.')),types.Part.from_bytes(data=source.read_bytes(),mime_type='image/jpeg')])]
            async for event in execute_v5_cad_turn(client=[],session=NativeSession(c),history=history,
                    project_folder=str(out),provider='ninerouter',openai_model=args.model,
                    thinking_level='medium',mcp_tools=tool_list):
                events.append(event)
                save('events.json',events)
                if event['event'] in ('status','phase_timing','error','done'):
                    print(event['event'],json.dumps(event['data'],ensure_ascii=False)[:1200],flush=True)
            # Reference enters only the independent evaluation stage, after generation.
            reference=json.loads((benchmark/'reference.json').read_text(encoding='utf8'))
            ledger=next((e['data'] for e in reversed(events) if e['event']=='blueprint_ledger_ready'),{})
            actual_params=ledger.get(reference['family'],{})
            source_errors=[f'{k}: expected {v}, read {actual_params.get(k)}' for k,v in reference['parameters'].items()
                if (actual_params.get(k) is not v if type(v) is bool else
                    type(actual_params.get(k)) not in (int,float) or abs(actual_params[k]-v)>.001)]
            checkpoint=next((e['data'] for e in reversed(events) if e['event']=='v5_checkpoint'),{})
            native_errors=['No native model checkpoint.']
            if checkpoint.get('doc_handle'):
                doc=checkpoint['doc_handle']
                info=await asyncio.to_thread(c.call,'model_info',{'doc':doc})
                faces=await asyncio.to_thread(c.call,'face_list',{'doc':doc,'limit':500})
                save('native.json',{'model_info':info,'faces':faces})
                native_errors=verify_native_tapered_bracket(reference['parameters'],info,faces)
            done=next((e['data'] for e in reversed(events) if e['event']=='done'),{})
            passed=done.get('status')=='completed' and done.get('save_verified') is True and not source_errors and not native_errors
            report={'passed':passed,'app_version':server.APP_VERSION,'model':args.model,
                'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(), 'response_cache_used':False,
                'reference_injected_into_prompt':False,'source_errors':source_errors,'native_errors':native_errors,
                'pipeline':done,'phase_times':[e['data'] for e in events if e['event']=='phase_timing'],
                'baseline':reference['baseline'],'total_evaluation_seconds':round(time.monotonic()-started,2)}
            save('evaluation.json',report)
            print('EVALUATION',json.dumps({k:report[k] for k in ('passed','source_errors','native_errors')},ensure_ascii=False),flush=True)
            return 0 if passed else 1
    finally:
        orchestrator.generate_openai_completion=original


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--benchmark',required=True)
    parser.add_argument('--source',default='source_drawing_13.jpg')
    parser.add_argument('--run',required=True)
    parser.add_argument('--model',default='cx/gpt-6-luna')
    sys.exit(asyncio.run(run(parser.parse_args())))
