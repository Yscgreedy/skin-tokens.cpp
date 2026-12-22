#include <skintokens/skintokens.hpp>

#include <cmath>
#include <iostream>
#include <limits>

int main(int argc, char ** argv) {
    skintokens::mesh triangle;
    triangle.vertices = {{0, 0, 0}, {0, 1, 0}, {1, 0, 0}};
    triangle.faces = {{{0, 1, 2}}};
    skintokens::skeleton rig;
    rig.names = {"root", "tip"};
    rig.parents = {-1, 0};
    rig.rest_positions = {{0, 0, 0}, {0, 1, 0}};
    const auto output = skintokens::make_geometric_binding(triangle, rig);
    if (!output || output->learned || output->joints.size() != 3 || output->weights.size() != 3) {
        std::cerr << "expected a complete geometric binding without a model\n";
        return 1;
    }
    const auto near = [](float a, float b) { return std::abs(a - b) < 1e-6F; };
    for (std::size_t vertex = 0; vertex < 3; ++vertex) {
        const auto & weights = output->weights[vertex];
        const auto & joints = output->joints[vertex];
        const bool tip = vertex == 1;
        if (joints[0] != (tip ? 1 : 0) || joints[1] != (tip ? 0 : 1) ||
            !near(weights[0], tip ? 100000.0F / 100001.0F : 0.5F) ||
            !near(weights[0] + weights[1], 1.0F) || weights[2] != 0 || weights[3] != 0) {
            std::cerr << "unexpected bone-segment influences for vertex " << vertex << '\n';
            return 1;
        }
    }
    if (argc == 2) {
        triangle.normals.assign(3, {0, 0, 1});
        skintokens::motion clip;
        clip.rig = rig;
        clip.frames = 2;
        clip.frames_per_second = 30;
        clip.local_rotations.assign(4, {});
        clip.root_translations = {{0, 0, 0}, {1, 0, 0}};
        if (!skintokens::save_skinned_animation_glb_file(argv[1], triangle, *output, clip)) return 1;
    }
    if (skintokens::make_geometric_binding({}, rig) || skintokens::make_geometric_binding(triangle, {})) return 1;
    rig.parents[0] = -2;
    if (skintokens::make_geometric_binding(triangle, rig)) return 1;
    rig.parents[0] = -1;
    rig.rest_positions[1].y = std::numeric_limits<float>::quiet_NaN();
    if (skintokens::make_geometric_binding(triangle, rig)) return 1;
    return 0;
}
