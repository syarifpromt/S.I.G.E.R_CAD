using SolidWorks.Interop.swconst;
using SolidWorksMcp.Core.Model;

namespace SolidWorksMcp.Core.Services;

public sealed partial class PropertiesService
{
    public Task<ConfigChangeResult> ConfigRenameAsync(string? doc, string name, string newName, CancellationToken ct = default) =>
        session.RunAsync("config_rename", ctx =>
        {
            var d = ctx.DocOfType(swDocumentTypes_e.swDocPART, swDocumentTypes_e.swDocASSEMBLY);
            NoOpenSketch(ctx, d, "config_rename");
            string previous = ExistingConfig(d, name);
            string target = (newName ?? "").Trim();
            if (target.Length == 0 || target.Any(char.IsControl))
                throw SwException.InvalidArgument("newName must be nonempty and contain no control characters.");
            var before = ConfigNames(d);
            if (before.Any(n => n != previous && n.Equals(target, StringComparison.OrdinalIgnoreCase)))
                throw SwException.InvalidArgument($"Configuration '{target}' already exists.");
            string active = ActiveConfig(d);
            var config = (SolidWorks.Interop.sldworks.IConfiguration)(object)d.GetConfigurationByName(previous);
            try
            {
                config.Name = target;
                var after = ConfigNames(d);
                if (!after.Contains(target, StringComparer.Ordinal) || after.Length != before.Length ||
                    before.Any(n => n != previous && !after.Contains(n, StringComparer.Ordinal)) ||
                    ActiveConfig(d) != (active == previous ? target : active))
                    throw new SwException(ErrorCodes.VerifyFailed, "Configuration rename did not verify.");
                return new ConfigChangeResult { Doc = ctx.Title(d), Configuration = target,
                    Previous = previous, Active = ActiveConfig(d), Configurations = after };
            }
            catch
            {
                try { config.Name = previous; }
                catch (Exception ex) { ctx.Warn($"Could not restore configuration name: {ex.Message}"); }
                throw;
            }
        }, RunOptions.Write(doc), ct);
}
