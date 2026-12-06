using System.ComponentModel;
using System.Diagnostics;
using System.Reflection;
using System.Text.Json;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Options;
using ModelContextProtocol;
using ModelContextProtocol.Protocol;
using ModelContextProtocol.Server;
using SolidWorksMcp.Core;
using SolidWorksMcp.Core.Model;
using SolidWorksMcp.Core.Services;
using SolidWorksMcp.Server.Hosting;

namespace SolidWorksMcp.Server.Tools;

public sealed record AtomicBatchStep(
    [property: Description("MCP tool name to execute (e.g. sketch_start, sketch_add, sketch_finish, feature_extrude).")] string Tool,
    [property: Description("Arguments object for the tool.")] JsonElement? Args = null);

[McpServerToolType, Toolset("automation")]
public sealed class AutomationTools(SwSession session, IServiceProvider services)
{
    private readonly AutomationService _svc = new(session);

    [McpServerTool(Name = "vba_run", Title = "Run VBA (last resort)", ReadOnly = false, Destructive = true, Idempotent = false, OpenWorld = true)]
    [McpMeta("anthropic/requiresUserInteraction", true)]
    [Description("Runs SolidWorks BASIC code (VBA-like) inside SOLIDWORKS — a last resort when no tool fits. Off unless the user set " +
                 "SWMCP_VBA=on. The API inside uses METERS and RADIANS: helpers MM(x) and DEG(a) convert. Predefined: swApp, swDoc (the " +
                 "target document), Echo(text) for output. Declare variables with Dim x As Object/Double/Long/String; don't name anything " +
                 "Log, Imp, Eqv or Mod. Returns the output, errors (trapped or from the error dialog), whether it compiled, and features added.")]
    public Task<string> VbaRun(
        IProgress<ProgressNotificationValue> progress,
        [Description("Statements to run (the body of a Sub; no Sub/End Sub needed).")] string code,
        [Description("Time limit in seconds (5-600).")] int timeoutS = 50,
        [Description("Document (handle, title or path) bound to swDoc; default: the target document.")] string? doc = null,
        CancellationToken cancellationToken = default) =>
        Output.Json(_svc.VbaRunAsync(doc, code, timeoutS, cancellationToken), progress, "vba_run");

    [McpServerTool(Name = "batch_execute_atomic", Title = "Execute atomic tool batch", ReadOnly = false, Destructive = false, Idempotent = false, OpenWorld = false)]
    [Description("Executes an ordered sequence of typed SOLIDWORKS MCP tool calls in one single stdio round-trip, stopping immediately " +
                 "on the first error when stopOnError is true. Used by the SIGER-DSL v5 compiler to eliminate per-step IPC overhead.")]
    public async Task<string> BatchExecuteAtomic(
        IProgress<ProgressNotificationValue> progress,
        [Description("Ordered list of {tool, args} steps to execute sequentially.")] IReadOnlyList<AtomicBatchStep> steps,
        [Description("Stop immediately on the first failed step (default true).")] bool stopOnError = true,
        CancellationToken cancellationToken = default)
    {
        if (steps is null || steps.Count == 0)
            throw SwException.InvalidArgument("'steps' must contain at least 1 step.");
        if (steps.Count > 64)
            throw SwException.InvalidArgument("'steps' exceeds the 64-step safety limit per atomic batch.");

        var collection = services.GetRequiredService<IOptions<McpServerOptions>>().Value.ToolCollection ?? [];
        var lookup = collection.ToDictionary(t => t.ProtocolTool.Name, t => t, StringComparer.Ordinal);
        var instanceCache = new Dictionary<Type, object>();
        var results = new List<object>(steps.Count);
        bool anyError = false;

        foreach (var step in steps)
        {
            cancellationToken.ThrowIfCancellationRequested();
            string name = (step.Tool ?? "").Trim();
            if (name is "" or "batch_execute_atomic" or "vba_run")
            {
                anyError = true;
                results.Add(new { tool = name, result = $"INVALID_ARGUMENT: Tool '{name}' is not allowed inside batch_execute_atomic.", isError = true, durationMs = 0 });
                if (stopOnError) break;
                continue;
            }
            if (!lookup.TryGetValue(name, out var mcpTool) || mcpTool.Metadata.OfType<MethodInfo>().FirstOrDefault() is not { } method)
            {
                anyError = true;
                results.Add(new { tool = name, result = $"INVALID_ARGUMENT: Unknown tool '{name}'.", isError = true, durationMs = 0 });
                if (stopOnError) break;
                continue;
            }

            var sw = Stopwatch.StartNew();
            try
            {
                object? target = null;
                if (!method.IsStatic && method.DeclaringType is { } declType)
                {
                    if (!instanceCache.TryGetValue(declType, out target))
                    {
                        target = ActivatorUtilities.CreateInstance(services, declType);
                        instanceCache[declType] = target;
                    }
                }

                var argsObj = step.Args is { ValueKind: JsonValueKind.Object } je ? je : default;
                var parameters = method.GetParameters();
                var invokeArgs = new object?[parameters.Length];
                for (int i = 0; i < parameters.Length; i++)
                {
                    var p = parameters[i];
                    if (p.ParameterType == typeof(CancellationToken))
                        invokeArgs[i] = cancellationToken;
                    else if (typeof(IProgress<ProgressNotificationValue>).IsAssignableFrom(p.ParameterType))
                        invokeArgs[i] = progress;
                    else if (p.Name is not null && argsObj.ValueKind == JsonValueKind.Object && argsObj.TryGetProperty(p.Name, out var propVal) && propVal.ValueKind != JsonValueKind.Null)
                        invokeArgs[i] = JsonSerializer.Deserialize(propVal, p.ParameterType, McpJson.Options);
                    else if (p.HasDefaultValue)
                        invokeArgs[i] = p.DefaultValue;
                    else
                        throw SwException.InvalidArgument($"Missing required argument '{p.Name}' for tool '{name}'.");
                }

                object? rawRet = method.Invoke(target, invokeArgs);
                string textOut = "";
                bool stepErr = false;
                if (rawRet is Task<string> strTask)
                {
                    textOut = await strTask.ConfigureAwait(false);
                }
                else if (rawRet is Task<CallToolResult> ctrTask)
                {
                    var ctr = await ctrTask.ConfigureAwait(false);
                    stepErr = ctr.IsError == true;
                    textOut = string.Join("\n", ctr.Content.OfType<TextContentBlock>().Select(b => b.Text));
                }
                else if (rawRet is Task genericTask)
                {
                    await genericTask.ConfigureAwait(false);
                }

                sw.Stop();
                if (stepErr) anyError = true;
                results.Add(new { tool = name, result = textOut, isError = stepErr, durationMs = (int)sw.ElapsedMilliseconds });
                if (stepErr && stopOnError) break;
            }
            catch (TargetInvocationException tie) when (tie.InnerException is SwException swEx)
            {
                sw.Stop();
                anyError = true;
                results.Add(new { tool = name, result = swEx.ToAgentText(), isError = true, durationMs = (int)sw.ElapsedMilliseconds });
                if (stopOnError) break;
            }
            catch (SwException swEx)
            {
                sw.Stop();
                anyError = true;
                results.Add(new { tool = name, result = swEx.ToAgentText(), isError = true, durationMs = (int)sw.ElapsedMilliseconds });
                if (stopOnError) break;
            }
            catch (Exception ex)
            {
                var inner = ex is TargetInvocationException { InnerException: { } ie } ? ie : ex;
                sw.Stop();
                anyError = true;
                string msg = inner is SwException s ? s.ToAgentText() : $"INTERNAL: {inner.GetType().Name}: {inner.Message}";
                results.Add(new { tool = name, result = msg, isError = true, durationMs = (int)sw.ElapsedMilliseconds });
                if (stopOnError) break;
            }
        }

        return JsonSerializer.Serialize(new
        {
            completedSteps = results.Count,
            totalSteps = steps.Count,
            isError = anyError,
            results,
        }, McpJson.Options);
    }
}
