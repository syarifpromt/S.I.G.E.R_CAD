using System.Globalization;
using System.Text.RegularExpressions;
using SolidWorksMcp.Core.Geometry;

namespace SolidWorksMcp.Core.Services;

/// <summary>
/// Interop-free pure geometry helpers for closed spline point normalization, loft end tangency planning,
/// anti-twist connector alignment, and resilient sketch revolve-axis matching.
/// </summary>
public static class OrganicCurveMath
{
    public const double DefaultTol = 1e-6; // m

    public sealed record LoftTangencyPlan(short StartType, short EndType, double Scale);
    public sealed record SketchLineCandidate(string Name, bool IsCenterline, Vec3 StartSketch, Vec3 EndSketch);
    public sealed record RevolveAxisMatch(string SegmentName, bool IsOnlyCenterline, string? Warning);

    private static string F(double v) => (v == 0 ? 0 : v).ToString("0.###", CultureInfo.InvariantCulture);

    private static string? Norm(string? s) =>
        string.IsNullOrWhiteSpace(s) ? null : s.Trim().ToLowerInvariant().Replace('-', '_').Replace(' ', '_');

    /// <summary>Deduplicates adjacent points and closes a spline loop when <paramref name="closed"/> is true.</summary>
    public static List<Vec3> PrepareSplinePoints(IReadOnlyList<Vec3> raw, bool closed, double tol = DefaultTol)
    {
        var pts = new List<Vec3>(raw.Count + 1);
        foreach (var p in raw)
        {
            if (pts.Count == 0 || pts[^1].DistanceTo(p) > tol)
                pts.Add(p);
        }
        if (closed)
        {
            bool alreadyClosed = pts.Count >= 2 && pts[0].DistanceTo(pts[^1]) <= tol;
            int distinctCount = alreadyClosed ? pts.Count - 1 : pts.Count;
            if (distinctCount < 3)
                throw SwException.InvalidArgument("A closed spline needs at least 3 distinct points.");
            if (!alreadyClosed)
                pts.Add(pts[0]);
        }
        else if (pts.Count < 2)
        {
            throw SwException.InvalidArgument("A spline needs at least 2 distinct points.");
        }
        return pts;
    }

    /// <summary>Maps none/normal tangency names to SOLIDWORKS swTangencyType_e values (0=none, 1=normal to profile).</summary>
    public static LoftTangencyPlan PlanLoftTangency(string? startTangency, string? endTangency, double? tangentScale)
    {
        static short Parse(string? raw, string arg) => Norm(raw) switch
        {
            null or "none" or "free" => 0,
            "normal" or "normal_to_profile" => 1,
            _ => throw SwException.InvalidArgument($"Unknown {arg} '{raw}'.", "Use 'none' or 'normal'."),
        };
        double scale = tangentScale ?? 1.0;
        if (!double.IsFinite(scale) || scale < 0.1 || scale > 10.0)
            throw SwException.InvalidArgument($"tangentScale must be between 0.1 and 10 (got {F(scale)}).");
        return new LoftTangencyPlan(Parse(startTangency, "startTangency"), Parse(endTangency, "endTangency"), scale);
    }

    /// <summary>
    /// Computes one consistent alignment pick point per loft profile along a shared reference direction perpendicular
    /// to the loft spine so asymmetric organic profiles (e.g. mouse / bottle cross-sections) do not twist.
    /// </summary>
    public static List<Vec3?> LoftAlignmentPoints(IReadOnlyList<IReadOnlyList<Vec3>> sections)
    {
        if (sections.Count < 2)
            return sections.Select(s => s.Count > 0 ? (Vec3?)s[0] : null).ToList();

        var centroids = sections.Select(pts =>
        {
            if (pts.Count == 0) return Vec3.Zero;
            var sum = Vec3.Zero;
            foreach (var p in pts) sum += p;
            return sum / pts.Count;
        }).ToList();

        var spine = centroids[^1] - centroids[0];
        if (spine.Length < 1e-7) spine = Vec3.UnitY;
        var sHat = spine.Normalized();

        var refCand = Vec3.UnitY - sHat * Vec3.UnitY.Dot(sHat);
        if (refCand.Length < 0.1) refCand = Vec3.UnitX - sHat * Vec3.UnitX.Dot(sHat);
        var rHat = refCand.Normalized();
        var tHat = sHat.Cross(rHat).Normalized();

        var result = new List<Vec3?>(sections.Count);
        for (int i = 0; i < sections.Count; i++)
        {
            var pts = sections[i];
            if (pts.Count == 0) { result.Add(null); continue; }
            var c = centroids[i];
            Vec3 best = pts[0];
            double bestScore = double.NegativeInfinity;
            foreach (var p in pts)
            {
                var d = p - c;
                double score = d.Dot(rHat) + 1e-3 * d.Dot(tHat);
                if (score > bestScore)
                {
                    bestScore = score;
                    best = p;
                }
            }
            result.Add(best);
        }
        return result;
    }

    /// <summary>
    /// Resolves semantic revolve-axis aliases ("centerline", "vertical", "horizontal", "y", "x") or miscounted
    /// batch centerline guesses (e.g. "Line21" when a spline + sole centerline produced "Line1") against sketch lines.
    /// Returns null when the exact requested segment already exists or no safe unambiguous match applies.
    /// </summary>
    public static RevolveAxisMatch? MatchSketchRevolveAxis(string? requestedName, IReadOnlyList<SketchLineCandidate> lines)
    {
        if (string.IsNullOrWhiteSpace(requestedName) || lines.Count == 0)
            return null;

        string trimmed = requestedName.Trim();
        // If an exact segment with that name exists, let standard EntityResolver handle it unchanged.
        if (lines.Any(l => string.Equals(l.Name, trimmed, StringComparison.OrdinalIgnoreCase)))
            return null;

        var centerlines = lines.Where(l => l.IsCenterline).ToList();
        string norm = Norm(trimmed) ?? "";

        // 1. Explicit centerline/auto placeholder aliases
        if (norm is "centerline" or "$centerline" or "auto" or "axis" or "revolve_axis" or "sumbu" or "sumbu_putar")
        {
            if (centerlines.Count == 1)
                return new RevolveAxisMatch(centerlines[0].Name, IsOnlyCenterline: true, Warning: null);
            return null;
        }

        // 2. Semantic vertical/horizontal axis aliases
        bool wantVertical = norm is "vertical" or "vertikal" or "y" or "+y" or "-y" or "y_axis" or "sumbu_y";
        bool wantHorizontal = norm is "horizontal" or "horisontal" or "x" or "+x" or "-x" or "x_axis" or "sumbu_x";
        if (wantVertical || wantHorizontal)
        {
            const double dirTol = 1e-5;
            const double axisPosTol = 1e-4; // 0.1 mm in meters

            bool MatchesDir(SketchLineCandidate c)
            {
                double dx = Math.Abs(c.EndSketch.X - c.StartSketch.X);
                double dy = Math.Abs(c.EndSketch.Y - c.StartSketch.Y);
                return wantVertical ? (dx <= dirTol && dy > dirTol) : (dy <= dirTol && dx > dirTol);
            }
            bool OnOriginAxis(SketchLineCandidate c) =>
                MatchesDir(c) && (wantVertical ? Math.Abs(c.StartSketch.X) <= axisPosTol : Math.Abs(c.StartSketch.Y) <= axisPosTol);
            static double Length(SketchLineCandidate c) => c.StartSketch.DistanceTo(c.EndSketch);

            // Prefer matching centerline first
            var dirCenterlines = centerlines.Where(MatchesDir).ToList();
            if (dirCenterlines.Count == 1)
            {
                var chosen = dirCenterlines[0];
                return new RevolveAxisMatch(
                    chosen.Name,
                    IsOnlyCenterline: centerlines.Count == 1,
                    Warning: $"Resolved axis alias '{trimmed}' to centerline '{chosen.Name}'.");
            }
            var originCenterlines = dirCenterlines.Where(OnOriginAxis).ToList();
            if (originCenterlines.Count == 1)
            {
                var chosen = originCenterlines[0];
                return new RevolveAxisMatch(
                    chosen.Name,
                    IsOnlyCenterline: centerlines.Count == 1,
                    Warning: $"Resolved axis alias '{trimmed}' to centerline '{chosen.Name}'.");
            }
            if (centerlines.Count == 1)
            {
                return new RevolveAxisMatch(
                    centerlines[0].Name,
                    IsOnlyCenterline: true,
                    Warning: $"Resolved axis alias '{trimmed}' to sole centerline '{centerlines[0].Name}'.");
            }

            // Fallback: solid sketch segment lying directly on sketch origin axis (x=0 or y=0)
            var originLines = lines.Where(OnOriginAxis).OrderByDescending(Length).ToList();
            if (originLines.Count >= 1)
            {
                var chosen = originLines[0];
                return new RevolveAxisMatch(
                    chosen.Name,
                    IsOnlyCenterline: false,
                    Warning: $"Resolved axis alias '{trimmed}' to sketch line '{chosen.Name}' on the sketch origin axis.");
            }
            return null;
        }

        // 3. Batch index guess mismatch (e.g. "Line21" after Spline1 + Line1) when sketch has exactly one centerline
        if (centerlines.Count == 1 && Regex.IsMatch(trimmed, @"^line\d+$", RegexOptions.IgnoreCase))
        {
            return new RevolveAxisMatch(
                centerlines[0].Name,
                IsOnlyCenterline: true,
                Warning: $"Sketch segment '{trimmed}' was not found; used the sketch's sole centerline '{centerlines[0].Name}'.");
        }

        return null;
    }
}
