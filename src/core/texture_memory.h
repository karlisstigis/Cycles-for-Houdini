// SPDX-License-Identifier: Apache-2.0
#pragma once
#include "shader_graph.h"
#include <memory>
#include <mutex>
#include <set>
#include <string>
#include <vector>
namespace ccl {
class Scene;
class ImageMetaData;
} // namespace ccl
namespace cycles_houdini {
// Working float pixels have already been conformed to scalar/RGBA storage.
void convert_texture_pixels(const ccl::ImageMetaData &metadata, void *pixels,
                            const OCIO_NAMESPACE::ConstCPUProcessorRcPtr &processor);
// Called only inside the accepted scene transaction. Preflight owns and checks
// pixels; the engine loader never calls a Houdini or Python provider.
// Cache folders where a generated texture copy could not be written during this session. Rendering then
// uses the original images; the session reports each folder once until a later copy there succeeds.
class TextureCacheReport {
public:
  void failed(const std::string &folder);
  void succeeded(const std::string &folder);
  std::vector<std::string> unwritable_folders() const;
  // Outdated copies that could not be replaced because a render or another program has them open.
  void in_use(const std::string &file, bool held);
  std::vector<std::string> files_in_use() const;

private:
  mutable std::mutex mutex_;
  std::set<std::string> folders_, files_;
};
// Where generated .tx copies of file textures are kept. An empty folder keeps each copy beside its image, in
// a "cycles_tx" subfolder; otherwise the absolute folder is shared by every image of the session.
struct TextureCacheSettings {
  std::string folder;
  std::shared_ptr<TextureCacheReport> report;
};
void install_memory_images(ccl::Scene &scene, ccl::ShaderGraph &graph, const ShaderGraphRequirements &requirements,
                           const TextureCacheSettings &cache);
} // namespace cycles_houdini
