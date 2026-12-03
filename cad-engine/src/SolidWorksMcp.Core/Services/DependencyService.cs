using SolidWorksMcp.Core.Com;
using SolidWorksMcp.Core.Model;

namespace SolidWorksMcp.Core.Services;

public sealed class DependencyRow
{
    public required string Name { get; init; }
    public required string Path { get; init; }
    public bool Exists { get; init; }
}

public sealed class DependencyResult : ToolResult
{
    public required IReadOnlyList<DependencyRow> Dependencies { get; init; }
    public int Missing { get; init; }
    public bool Recursive { get; init; }
}

public sealed class DependencyService(SwSession session)
{
    public Task<DependencyResult> ListAsync(string? doc, bool recursive, CancellationToken ct = default) =>
        session.RunAsync("doc_dependencies", ctx =>
        {
            var d = ctx.Doc;
            // Disable read-only flags/imported suffixes: the native result is name/path pairs.
            var raw = ComArgs.Strings((object?)d.Extension.GetDependencies(recursive, true, false, true, false));
            if (raw.Length % 2 != 0)
                throw new SwException(ErrorCodes.VerifyFailed, "Unexpected dependency array: expected name/path pairs.");
            var rows = new List<DependencyRow>();
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            for (int i = 0; i < raw.Length; i += 2)
            {
                string path = raw[i + 1];
                if (!seen.Add(path + "\0" + raw[i])) continue;
                rows.Add(new DependencyRow { Name = raw[i], Path = path, Exists = File.Exists(path) });
            }
            return new DependencyResult { Doc = ctx.Title(d), Dependencies = rows,
                Missing = rows.Count(r => !r.Exists), Recursive = recursive };
        }, RunOptions.Read(doc), ct);
}
