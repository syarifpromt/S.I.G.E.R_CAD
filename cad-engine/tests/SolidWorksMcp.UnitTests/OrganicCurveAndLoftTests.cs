using SolidWorksMcp.Core;
using SolidWorksMcp.Core.Geometry;
using SolidWorksMcp.Core.Services;
using Xunit;

namespace SolidWorksMcp.UnitTests;

public class OrganicCurveAndLoftTests
{
    [Fact]
    public void Closed_spline_appends_first_point_and_deduplicates_adjacent_points()
    {
        var raw = new[]
        {
            new Vec3(0, 0, 0),
            new Vec3(0.02, 0.01, 0),
            new Vec3(0.02, 0.01, 0), // duplicate
            new Vec3(0.01, 0.03, 0),
        };
        var prepared = OrganicCurveMath.PrepareSplinePoints(raw, closed: true);
        Assert.Equal(4, prepared.Count);
        Assert.Equal(prepared[0], prepared[^1]);
    }

    [Fact]
    public void Closed_spline_keeps_already_closed_loop_and_rejects_under_3_distinct()
    {
        var alreadyClosed = new[]
        {
            new Vec3(0, 0, 0),
            new Vec3(0.02, 0, 0),
            new Vec3(0.01, 0.02, 0),
            new Vec3(0, 0, 0),
        };
        var prepared = OrganicCurveMath.PrepareSplinePoints(alreadyClosed, closed: true);
        Assert.Equal(4, prepared.Count);
        Assert.Equal(prepared[0], prepared[^1]);

        var tooFew = new[] { new Vec3(0, 0, 0), new Vec3(0.02, 0, 0), new Vec3(0, 0, 0) };
        var ex = Assert.Throws<SwException>(() => OrganicCurveMath.PrepareSplinePoints(tooFew, closed: true));
        Assert.Equal(ErrorCodes.InvalidArgument, ex.Code);
    }

    [Fact]
    public void Open_spline_does_not_force_closure()
    {
        var raw = new[] { new Vec3(0, 0, 0), new Vec3(0.01, 0.02, 0), new Vec3(0.03, 0.02, 0) };
        var prepared = OrganicCurveMath.PrepareSplinePoints(raw, closed: false);
        Assert.Equal(3, prepared.Count);
        Assert.NotEqual(prepared[0], prepared[^1]);
    }

    [Fact]
    public void Loft_tangency_parses_none_and_normal_and_validates_scale()
    {
        var def = OrganicCurveMath.PlanLoftTangency(null, null, null);
        Assert.Equal(0, def.StartType);
        Assert.Equal(0, def.EndType);
        Assert.Equal(1.0, def.Scale);

        var norm = OrganicCurveMath.PlanLoftTangency("normal", "normal_to_profile", 1.5);
        Assert.Equal(1, norm.StartType);
        Assert.Equal(1, norm.EndType);
        Assert.Equal(1.5, norm.Scale);

        Assert.Throws<SwException>(() => OrganicCurveMath.PlanLoftTangency("invalid", null, null));
        Assert.Throws<SwException>(() => OrganicCurveMath.PlanLoftTangency("normal", null, 0.0));
        Assert.Throws<SwException>(() => OrganicCurveMath.PlanLoftTangency("normal", null, 25.0));
    }

    [Fact]
    public void Loft_alignment_picks_consistent_top_extremes_regardless_of_point_order()
    {
        // Two mouse-like cross-sections along X (x=0 and x=0.05), with shuffled starting vertices.
        var sec0 = new[]
        {
            new Vec3(0, 0, -0.02),
            new Vec3(0, 0.025, 0),   // top ridge
            new Vec3(0, 0, 0.02),
            new Vec3(0, -0.005, 0),
        };
        var sec1 = new[]
        {
            new Vec3(0.05, -0.005, 0), // shifted start order!
            new Vec3(0.05, 0, 0.03),
            new Vec3(0.05, 0.038, 0),  // top ridge
            new Vec3(0.05, 0, -0.03),
        };
        var picks = OrganicCurveMath.LoftAlignmentPoints([sec0, sec1]);
        Assert.Equal(2, picks.Count);
        Assert.Equal(new Vec3(0, 0.025, 0), picks[0]);
        Assert.Equal(new Vec3(0.05, 0.038, 0), picks[1]);
    }

    [Fact]
    public void Revolve_axis_resolves_semantic_centerline_vertical_and_miscounted_batch_line()
    {
        var withCenterline = new[]
        {
            new OrganicCurveMath.SketchLineCandidate("Line1", IsCenterline: true, new Vec3(0, 0, 0), new Vec3(0, 0.08, 0)),
            new OrganicCurveMath.SketchLineCandidate("Line2", IsCenterline: false, new Vec3(0.09, 0.075, 0), new Vec3(0.087, 0.075, 0)),
        };

        // Exact segment name returns null so normal EntityResolver runs untouched.
        Assert.Null(OrganicCurveMath.MatchSketchRevolveAxis("Line1", withCenterline));

        // Semantic centerline alias resolves cleanly to sole centerline.
        var byAlias = OrganicCurveMath.MatchSketchRevolveAxis("centerline", withCenterline);
        Assert.NotNull(byAlias);
        Assert.Equal("Line1", byAlias!.SegmentName);
        Assert.True(byAlias.IsOnlyCenterline);

        // Miscounted batch name (e.g. "Line21" after a 21-point spline + Line1 centerline) falls back to sole centerline.
        var byMiscount = OrganicCurveMath.MatchSketchRevolveAxis("Line21", withCenterline);
        Assert.NotNull(byMiscount);
        Assert.Equal("Line1", byMiscount!.SegmentName);
        Assert.True(byMiscount.IsOnlyCenterline);
        Assert.NotNull(byMiscount.Warning);

        // "vertical" without any centerline picks the sketch line on x = 0.
        var solidOnly = new[]
        {
            new OrganicCurveMath.SketchLineCandidate("Line1", IsCenterline: false, new Vec3(0, 0, 0), new Vec3(0.04, 0, 0)),
            new OrganicCurveMath.SketchLineCandidate("Line19", IsCenterline: false, new Vec3(0, 0.01, 0), new Vec3(0, 0, 0)),
        };
        var byVertical = OrganicCurveMath.MatchSketchRevolveAxis("vertical", solidOnly);
        Assert.NotNull(byVertical);
        Assert.Equal("Line19", byVertical!.SegmentName);
        Assert.False(byVertical.IsOnlyCenterline);
    }
}
