// SPDX-License-Identifier: Apache-2.0
// Engine framing that configure_camera_projection derives from the image size,
// pixel aspect and lens: wide, square and tall images, with and without
// non-square pixels. No device, scene or render is needed.
#include "../core/session_utils.h"
#include <cmath>
#include <iostream>
#include <stdexcept>
#include <string>
using namespace cycles_houdini;
using namespace cycles_houdini::session_detail;
namespace {
void require(bool value, const std::string &message) {
  if (!value)
    throw std::runtime_error("Camera projection contract failed: " + message);
}
bool nearly(double a, double b) { return std::abs(a - b) <= 1e-5 * std::max(1.0, std::abs(b)); }
std::string size_label(int width, int height, float pixel_aspect) {
  return std::to_string(width) + "x" + std::to_string(height) + " pixel aspect " + std::to_string(pixel_aspect);
}
SessionConfig config(int width, int height) {
  SessionConfig result;
  result.width = width;
  result.height = height;
  return result;
}
// Houdini's horizontal aperture spans the image width. The adapters store the
// field of view on the shorter raster side (scene_adapter.cpp, soho_adapter.py).
float short_axis_fov(double half_tangent, int width, int height) {
  return float(2 * std::atan(half_tangent / std::max(1.0, double(width) / height)));
}
// Half tangents of the rays through the left/right and bottom/top image edges.
std::pair<double, double> edge_tangents(const ccl::Camera &camera) {
  const double tangent = std::tan(double(camera.get_fov()) / 2);
  return {camera.get_viewplane_right() * tangent, camera.get_viewplane_top() * tangent};
}
void perspective(int width, int height, float pixel_aspect) {
  const auto label = size_label(width, height, pixel_aspect);
  const double horizontal = .4; // aperture / (2 * focal)
  CameraData c;
  c.pixel_aspect = pixel_aspect;
  c.short_axis_fov = short_axis_fov(horizontal, width, height);
  c.intrinsic_motion = {{c.short_axis_fov, c.near_clip, c.far_clip, c.ortho_scale, {}},
                        {c.short_axis_fov, c.near_clip, c.far_clip, c.ortho_scale, {}},
                        {c.short_axis_fov, c.near_clip, c.far_clip, c.ortho_scale, {}}};
  require(!camera_intrinsic_error(c.intrinsic_motion.front(), false, width, height, pixel_aspect),
          "valid lens rejected at " + label);
  ccl::Camera camera;
  configure_camera_projection(&camera, c, config(width, height));
  require(camera.get_viewplane_left() == -camera.get_viewplane_right() &&
              camera.get_viewplane_bottom() == -camera.get_viewplane_top(),
          "viewplane is not centred at " + label);
  // The image width spans the aperture; the height follows from the raster and
  // the pixel aspect, so a sphere stays round in every orientation.
  const auto [x, y] = edge_tangents(camera);
  require(nearly(x, horizontal), "horizontal field of view at " + label);
  require(nearly(y, horizontal * height / (double(width) * pixel_aspect)), "vertical field of view at " + label);
  // The shorter side of the displayed image spans [-1, 1], as in the engine.
  require(nearly(std::min(camera.get_viewplane_right(), camera.get_viewplane_top()), 1),
          "viewplane short side at " + label);
  if (pixel_aspect == 1) {
    ccl::Camera reference;
    reference.set_camera_type(ccl::CAMERA_PERSPECTIVE);
    reference.set_full_width(width);
    reference.set_full_height(height);
    reference.compute_auto_viewplane();
    require(reference.viewplane == camera.viewplane, "viewplane differs from the engine's own at " + label);
  }
  // Shutter samples scale the same viewplane by their own field of view.
  const auto &packed = camera.get_intrinsic_motion();
  require(packed.size() == 3 * 24, "intrinsic motion layout at " + label);
  for (int step = 0; step < 3; ++step)
    require(nearly(packed[step * 24 + 2], std::tan(double(camera.get_fov()) / 2)),
            "intrinsic motion field of view at " + label);
}
void orthographic(int width, int height, float pixel_aspect) {
  const auto label = size_label(width, height, pixel_aspect);
  const double orthowidth = 4; // Houdini: Ortho Width spans the image width.
  CameraData c;
  c.orthographic = true;
  c.pixel_aspect = pixel_aspect;
  c.ortho_scale = float(orthowidth * height / width);
  c.intrinsic_motion = {{c.short_axis_fov, c.near_clip, c.far_clip, c.ortho_scale, {}},
                        {c.short_axis_fov, c.near_clip, c.far_clip, c.ortho_scale, {}},
                        {c.short_axis_fov, c.near_clip, c.far_clip, c.ortho_scale, {}}};
  ccl::Camera camera;
  configure_camera_projection(&camera, c, config(width, height));
  const double span_x = camera.get_viewplane_right() - camera.get_viewplane_left(),
               span_y = camera.get_viewplane_top() - camera.get_viewplane_bottom();
  require(nearly(span_x, orthowidth), "orthographic width at " + label);
  require(nearly(span_y, orthowidth * height / (double(width) * pixel_aspect)), "orthographic height at " + label);
  const auto &packed = camera.get_intrinsic_motion();
  require(packed.size() == 3 * 24 && nearly(packed[3], span_y), "orthographic intrinsic motion at " + label);
}
} // namespace
int main() {
  try {
    int cases = 0;
    struct Size {
      int width, height;
      float pixel_aspect;
    };
    // Wide, square and tall rasters, and non-square pixels that turn a tall
    // raster into a wide image (and the other way round).
    const Size sizes[] = {{160, 90, 1},    {120, 120, 1}, {90, 160, 1},     {1080, 1920, 1},
                          {1920, 1080, 1}, {270, 480, 1}, {160, 90, .5f},   {90, 160, 2},
                          {90, 160, .5f},  {160, 90, 2},  {120, 120, .75f}, {120, 120, 1.5f}};
    for (const auto &s : sizes) {
      perspective(s.width, s.height, s.pixel_aspect);
      orthographic(s.width, s.height, s.pixel_aspect);
      cases += 2;
    }
    std::cout << "Camera projection contracts passed (" << cases << " cases)\n";
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
