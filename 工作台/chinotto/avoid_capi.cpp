// Thin extern "C" bridge exposing Adaptagrams libavoid Orthogonal Router + VPSC Channel Nudging to Python ctypes.
#include "libavoid/libavoid.h"
#include <vector>

using namespace Avoid;

extern "C" {

void* ca_create_router(
    double ideal_nudge,
    double shape_buf,
    double seg_penalty,
    double crossing_penalty
) {
    Router* router = new Router(OrthogonalRouting);
    router->setRoutingParameter(idealNudgingDistance, ideal_nudge);
    router->setRoutingParameter(shapeBufferDistance, shape_buf);
    router->setRoutingParameter(segmentPenalty, seg_penalty);
    if (crossing_penalty > 0.0) {
        router->setRoutingParameter(crossingPenalty, crossing_penalty);
    }
    router->setRoutingOption(nudgeOrthogonalSegmentsConnectedToShapes, true);
    router->setRoutingOption(nudgeOrthogonalTouchingColinearSegments, true);
    router->setRoutingOption(performUnifyingNudgingPreprocessingStep, true);
    router->setRoutingOption(nudgeSharedPathsWithCommonEndPoint, true);
    return static_cast<void*>(router);
}

void ca_destroy_router(void* r) {
    if (!r) return;
    delete static_cast<Router*>(r);
}

void ca_add_rect_obstacle(void* r, unsigned int id, double x0, double y0, double x1, double y1) {
    if (!r) return;
    Router* router = static_cast<Router*>(r);
    if (x1 <= x0 + 1e-3 || y1 <= y0 + 1e-3) return;
    Rectangle rect(Point(x0, y0), Point(x1, y1));
    new ShapeRef(router, rect, id);
}

void ca_add_poly_obstacle(void* r, unsigned int id, const double* xy, int n_pts) {
    if (!r || !xy || n_pts < 3) return;
    Router* router = static_cast<Router*>(r);
    Polygon poly(n_pts);
    for (int i = 0; i < n_pts; ++i) {
        poly.ps[i] = Point(xy[2 * i], xy[2 * i + 1]);
    }
    new ShapeRef(router, poly, id);
}

void* ca_add_connector(
    void* r,
    unsigned int id,
    double x0, double y0, unsigned int dir0,
    double x1, double y1, unsigned int dir1
) {
    if (!r) return nullptr;
    Router* router = static_cast<Router*>(r);
    ConnEnd src(Point(x0, y0), dir0 ? static_cast<ConnDirFlags>(dir0) : ConnDirAll);
    ConnEnd dst(Point(x1, y1), dir1 ? static_cast<ConnDirFlags>(dir1) : ConnDirAll);
    ConnRef* conn = new ConnRef(router, src, dst, id);
    conn->setRoutingType(ConnType_Orthogonal);
    return static_cast<void*>(conn);
}

void ca_set_checkpoints(void* c, const double* xy, int n_pts) {
    if (!c || !xy || n_pts <= 0) return;
    ConnRef* conn = static_cast<ConnRef*>(c);
    std::vector<Checkpoint> cps;
    cps.reserve(n_pts);
    for (int i = 0; i < n_pts; ++i) {
        cps.emplace_back(Point(xy[2 * i], xy[2 * i + 1]));
    }
    conn->setRoutingCheckpoints(cps);
}

void ca_process(void* r) {
    if (!r) return;
    static_cast<Router*>(r)->processTransaction();
}

int ca_get_route_len(void* c) {
    if (!c) return 0;
    const PolyLine& route = static_cast<ConnRef*>(c)->displayRoute();
    return static_cast<int>(route.size());
}

int ca_get_route_pts(void* c, double* out_xy, int max_pts) {
    if (!c || !out_xy || max_pts <= 0) return 0;
    const PolyLine& route = static_cast<ConnRef*>(c)->displayRoute();
    int n = static_cast<int>(route.size());
    if (n > max_pts) n = max_pts;
    for (int i = 0; i < n; ++i) {
        out_xy[2 * i] = route.at(i).x;
        out_xy[2 * i + 1] = route.at(i).y;
    }
    return n;
}

} // extern "C"
