// SPDX-License-Identifier: Apache-2.0
#include "texture_memory.h"
#include "scene/image.h"
#include "scene/image_loader.h"
#include "scene/image_oiio.h"
#include "util/image_metadata.h"
#include "staged_output.h"
#include "color_internal.h"
#include "cycles_houdini/texture_cache.h"
#include "cycles_houdini/snapshot.h"
#include <OpenImageIO/imagebuf.h>
#include <OpenImageIO/imagebufalgo.h>
#include "scene/scene.h"
#include "scene/shader_nodes.h"
#include "util/md5.h"
#include "util/colorspace.h"
#include "util/image_maketx.h"
#include "util/path.h"
#include <algorithm>
#include <chrono>
#include <optional>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <regex>
#include <stdexcept>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <Windows.h>
#endif

namespace cycles_houdini {
struct TextureCachePayload {
  TextureAsset asset;
  std::string source, destination, folder;
  int alpha_type{};
};
void validate_texture_image(const TextureImageData &image) {
  for (const auto *text : {&image.source, &image.colorspace, &image.error})
    if (text->size() > 65536 || text->find('\0') != std::string::npos)
      throw std::invalid_argument("Owned image text metadata is invalid");
  if (!image.source.starts_with("op:") || image.source.find('\0') != std::string::npos ||
      !std::isfinite(image.evaluation_time))
    throw std::invalid_argument("Owned image has an invalid source or evaluation time");
  if (image.revision.size() != 32 || !std::all_of(image.revision.begin(), image.revision.end(), [](char c) {
        return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
      }))
    throw std::invalid_argument("Owned image has an invalid revision");
  if (!image.error.empty()) {
    if (image.width || image.height || image.channels || !image.pixels.empty())
      throw std::invalid_argument("Failed image carries an unexpected pixel payload");
    return;
  }
  if (image.width < 1 || image.height < 1 || image.channels < 1 || image.channels > 4)
    throw std::invalid_argument("Owned image dimensions/channels are invalid");
  const auto count = std::uint64_t(image.width) * image.height * image.channels;
  if (count > std::uint64_t(2) * 1024 * 1024 * 1024 / sizeof(float) || count != image.pixels.size())
    throw std::invalid_argument("Owned image pixel layout exceeds its allocation contract");
  if (!std::all_of(image.pixels.begin(), image.pixels.end(), [](float value) { return std::isfinite(value); }))
    throw std::invalid_argument("Owned image contains non-finite pixels");
}
std::string texture_image_revision(const TextureImageData &image) {
  ccl::MD5Hash hash;
  const auto text = [&](const std::string &value) {
    const std::uint64_t size = value.size();
    hash.append(reinterpret_cast<const std::uint8_t *>(&size), sizeof(size));
    for (std::size_t offset = 0; offset < value.size();) {
      const auto chunk = std::min<std::size_t>(value.size() - offset, 64 * 1024 * 1024);
      hash.append(reinterpret_cast<const std::uint8_t *>(value.data() + offset), int(chunk));
      offset += chunk;
    }
  };
  text(image.source);
  text(image.colorspace);
  text(image.error);
  for (const auto value : {image.width, image.height, image.channels})
    hash.append(reinterpret_cast<const std::uint8_t *>(&value), sizeof(value));
  // Time identifies a capture request, not different pixel contents. Static
  // images acquired at multiple shutter times can share one engine image.
  hash.append(image.unassociated_alpha ? "straight" : "associated");
  const auto *bytes = reinterpret_cast<const std::uint8_t *>(image.pixels.data());
  for (std::size_t offset = 0, size = image.pixels.size() * sizeof(float); offset < size;) {
    const auto chunk = std::min<std::size_t>(size - offset, 64 * 1024 * 1024);
    hash.append(bytes + offset, int(chunk));
    offset += chunk;
  }
  return hash.get_hex();
}
void TextureCacheReport::failed(const std::string &folder) {
  std::lock_guard lock(mutex_);
  folders_.insert(folder);
}
void TextureCacheReport::succeeded(const std::string &folder) {
  std::lock_guard lock(mutex_);
  folders_.erase(folder);
}
std::vector<std::string> TextureCacheReport::unwritable_folders() const {
  std::lock_guard lock(mutex_);
  return {folders_.begin(), folders_.end()};
}
void TextureCacheReport::in_use(const std::string &file, bool held) {
  std::lock_guard lock(mutex_);
  if (held)
    files_.insert(file);
  else
    files_.erase(file);
}
std::vector<std::string> TextureCacheReport::files_in_use() const {
  std::lock_guard lock(mutex_);
  return {files_.begin(), files_.end()};
}
namespace {
namespace fs = std::filesystem;
constexpr const char *cache_producer = "cycles_houdini.generated_texture/2";
constexpr const char *legacy_cache_producer = "cycles_houdini.generated_texture/1";
std::string path_text(const fs::path &path) {
  const auto text = path.generic_u8string();
  return {text.begin(), text.end()};
}
// The folder that holds the copies of one image: the session's folder, or "cycles_tx" beside the image.
fs::path cache_directory(const std::string &source, const std::string &folder) {
  if (!folder.empty())
    return fs::u8path(folder).lexically_normal();
  return (fs::absolute(fs::u8path(source)).lexically_normal().parent_path() / "cycles_tx").lexically_normal();
}
// A shared folder distinguishes equally named images by their path relative to the folder, as the engine
// does for an absolute cache path; a moved project keeps its names when its textures move with it.
std::string relative_source(const std::string &source, const fs::path &directory) {
  const auto input = fs::absolute(fs::u8path(source)).lexically_normal();
  const auto relative = input.lexically_relative(directory);
  return path_text(relative.empty() ? input : relative);
}
std::string alpha_name(ccl::ImageAlphaType alpha) {
  switch (alpha) {
  case ccl::IMAGE_ALPHA_ASSOCIATED:
    return "associated";
  case ccl::IMAGE_ALPHA_UNASSOCIATED:
    return "unassociated";
  case ccl::IMAGE_ALPHA_CHANNEL_PACKED:
    return "channel_packed";
  case ccl::IMAGE_ALPHA_IGNORE:
    return "ignore";
  default:
    return "auto";
  }
}
// The engine's own name for a copy of this image in this folder (unique_filename_tx in
// util/image_maketx.cpp): "<image file name>.<format version>-<treatment fingerprint>.tx". The engine
// fingerprints primaries, colour space, alpha and format, plus the image's path relative to an absolute
// folder. Matching it exactly lets the stock loader, which keeps UDIM tile culling, find these copies.
// Source contents are not part of the name: a changed image replaces its copy in place, and freshness,
// including the OCIO configuration, is decided by the copy's marker.
std::string cache_destination(const std::string &source, const std::string &folder, ccl::ustring colorspace,
                              ccl::ImageAlphaType alpha) {
  const auto directory = cache_directory(source, folder);
  ccl::MD5Hash hash;
  hash.append("xyz_to_scene_linear:" + ccl::ColorSpaceManager::get_xyz_to_scene_linear_rgb_string());
  hash.append("colorspace:" + (ccl::ColorSpaceManager::colorspace_is_data(colorspace) ? ccl::u_colorspace_data.string()
                                                                                      : colorspace.string()));
  hash.append("alpha:" + alpha_name(alpha));
  hash.append("color_conversion:rgb_only/1");
  hash.append("format:plain");
  if (!folder.empty())
    hash.append("filepath:" + ccl::path_normalize(ccl::path_make_relative(source, folder)));
  const auto name = path_text(fs::u8path(source).filename()) + "." + std::to_string(TX_FILE_FORMAT_VERSION) + "-" +
                    hash.get_hex() + ".tx";
  return path_text(directory / fs::u8path(name));
}
bool linked_path(const fs::path &target) {
  for (auto path = target; !path.empty();) {
    std::error_code error;
    if (fs::is_symlink(fs::symlink_status(path, error)))
      return true;
#ifdef _WIN32
    const auto attributes = GetFileAttributesW(path.c_str());
    if (attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_REPARSE_POINT))
      return true;
#endif
    const auto parent = path.parent_path();
    if (parent == path)
      break;
    path = parent;
  }
  return false;
}
// A generated copy lives directly in the image's cache folder, is named after the image and is never the
// image itself. Links in any existing ancestor are rejected. Python also rejects hardlinks before explicit
// actions; automatic rendering retains source fallback.
bool safe_cache_path(const std::string &source, const std::string &destination, const std::string &folder) {
  if (source.empty() || destination.empty() || (!folder.empty() && !fs::u8path(folder).is_absolute()))
    return false;
  const auto input = fs::absolute(fs::u8path(source)).lexically_normal();
  const auto output = fs::absolute(fs::u8path(destination)).lexically_normal();
  const auto name = path_text(output.filename());
  const auto prefix = path_text(input.filename()) + ".";
  if (output == input || output.parent_path() != cache_directory(source, folder) || !name.starts_with(prefix) ||
      !std::regex_match(name.substr(prefix.size()), std::regex("(?:[0-9]+-|portable-)[0-9a-fA-F]{32}\\.tx")))
    return false;
  return !linked_path(output);
}
struct SourceStamp {
  std::uintmax_t size{};
  std::int64_t modified{};
  bool operator==(const SourceStamp &) const = default;
};
std::optional<SourceStamp> source_stamp(const std::string &source) {
  std::error_code error;
  const auto path = fs::u8path(source);
  const auto size = fs::file_size(path, error);
  if (error)
    return {};
  const auto modified = fs::last_write_time(path, error);
  if (error)
    return {};
  return SourceStamp{size, static_cast<std::int64_t>(modified.time_since_epoch().count())};
}
std::string lower(std::string text) {
  std::transform(text.begin(), text.end(), text.begin(), [](unsigned char c) { return char(std::tolower(c)); });
  return text;
}
std::string source_id(const std::string &source) {
  ccl::MD5Hash hash;
  hash.append(source);
  return lower(hash.get_hex());
}
std::optional<std::string> file_digest(const fs::path &path) {
  std::ifstream input(path, std::ios::binary);
  if (!input)
    return {};
  ccl::MD5Hash contents;
  std::array<char, 64 * 1024> buffer;
  while (input) {
    input.read(buffer.data(), buffer.size());
    contents.append(reinterpret_cast<const std::uint8_t *>(buffer.data()), int(input.gcount()));
  }
  if (!input.eof())
    return {};
  return lower(contents.get_hex());
}
// The ownership marker beside each copy. Version 2 also records the source file it was made from, so the
// copy's freshness can be decided without its name. Version 1 copies (the earlier per-revision folders)
// are only recognised as owned, never used.
struct CacheMarker {
  bool current{};
  std::string source, digest;
  std::uintmax_t size{};
  SourceStamp stamp;
  std::string configuration;
};
std::optional<CacheMarker> read_marker(const std::string &destination) {
  std::error_code error;
  const auto path = fs::u8path(destination + ".ch-cache");
  if (!fs::is_regular_file(fs::symlink_status(path, error)) || fs::file_size(path, error) > 256 || error)
    return {};
  std::ifstream input(path, std::ios::binary);
  std::vector<std::string> fields;
  for (std::string line; fields.size() < 7 && std::getline(input, line);)
    fields.push_back(line);
  const auto number = [](const std::string &text) {
    return !text.empty() && text.size() < 20 &&
           std::all_of(text.begin(), text.end(), [](char c) { return c >= '0' && c <= '9'; });
  };
  const auto hex = std::regex("[0-9a-fA-F]{32}");
  CacheMarker marker;
  if (fields.size() == 4 && fields[0] == legacy_cache_producer)
    marker.current = false;
  else if (fields.size() == 7 && fields[0] == cache_producer && number(fields[4]) && std::regex_match(fields[6], hex) &&
           (number(fields[5]) || (fields[5].size() > 1 && fields[5][0] == '-' && number(fields[5].substr(1)))))
    marker.current = true;
  else
    return {};
  if (!std::regex_match(fields[1], hex) || !std::regex_match(fields[2], hex) || !number(fields[3]))
    return {};
  marker.source = lower(fields[1]);
  marker.digest = lower(fields[2]);
  marker.size = std::stoull(fields[3]);
  if (marker.current)
    marker.stamp = {std::stoull(fields[4]), std::stoll(fields[5])};
  if (marker.current)
    marker.configuration = lower(fields[6]);
  return marker;
}
bool marked_for(const CacheMarker &marker, const std::string &source, const std::string &destination) {
  std::error_code error;
  const auto path = fs::u8path(destination);
  if (marker.source != source_id(source) || !fs::is_regular_file(fs::symlink_status(path, error)))
    return false;
  const auto links = fs::hard_link_count(path, error);
  if (error || links != 1)
    return false;
  const auto size = fs::file_size(path, error);
  return !error && size == marker.size;
}
// A copy may be used for rendering only when its marker names this image and the image is unchanged since.
bool fresh_copy(const std::string &source, const std::string &destination, const std::string &configuration) {
  const auto marker = read_marker(destination);
  const auto stamp = source_stamp(source);
  return marker && marker->current && stamp && marker->stamp == *stamp &&
         marker->configuration == source_id(configuration) && marked_for(*marker, source, destination);
}
// A file may be replaced only when the renderer made it for this image and its bytes are unchanged.
bool owned_copy(const std::string &source, const std::string &destination) {
  const auto marker = read_marker(destination);
  if (!marker || !marked_for(*marker, source, destination))
    return false;
  const auto digest = file_digest(fs::u8path(destination));
  return digest && *digest == marker->digest;
}
// True when another handle keeps an existing file open without delete sharing, so it cannot be replaced.
bool file_in_use(const std::string &path) {
#ifdef _WIN32
  const auto handle =
      CreateFileW(fs::u8path(path).c_str(), DELETE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
                  OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
  if (handle == INVALID_HANDLE_VALUE) {
    const auto error = GetLastError();
    return error == ERROR_SHARING_VIOLATION || error == ERROR_LOCK_VIOLATION;
  }
  CloseHandle(handle);
#else
  (void)path;
#endif
  return false;
}
bool folder_writable(const fs::path &folder) {
  std::error_code error;
  if (!fs::is_directory(folder, error))
    return false;
  const auto probe =
      folder / fs::u8path(".cycles_houdini_write_test." +
                          source_id(path_text(folder) +
                                    std::to_string(std::chrono::steady_clock::now().time_since_epoch().count())));
  bool writable;
  {
    std::ofstream output(probe, std::ios::binary);
    writable = bool(output << 'x');
  }
  fs::remove(probe, error);
  return writable;
}
// Prepare the copy's folder. A folder that cannot be created is reported and the image renders as is.
bool prepare_cache_folder(const std::string &source, const std::string &destination, const std::string &folder,
                          const TextureCacheSettings &cache) {
  std::error_code error;
  const auto directory = fs::u8path(destination).parent_path();
  fs::create_directories(directory, error);
  if (error || !fs::is_directory(directory, error) || !safe_cache_path(source, destination, folder)) {
    if (cache.report)
      cache.report->failed(path_text(directory));
    return false;
  }
  return true;
}
void report_generation(const std::string &destination, bool generated, const TextureCacheSettings &cache) {
  const auto directory = fs::u8path(destination).parent_path();
  if (!cache.report)
    return;
  if (generated) {
    cache.report->succeeded(path_text(directory));
    cache.report->in_use(destination, false);
  } else if (file_in_use(destination))
    cache.report->in_use(destination, true);
  else if (!folder_writable(directory))
    cache.report->failed(path_text(directory));
}
void record_generated_cache(const std::string &source, const std::string &destination, const std::string &folder,
                            const SourceStamp &stamp, const std::string &configuration) {
  if (!safe_cache_path(source, destination, folder))
    return;
  try {
    const auto path = fs::u8path(destination);
    if (!fs::is_regular_file(path) || fs::hard_link_count(path) != 1)
      return;
    const auto digest = file_digest(path);
    if (!digest)
      return;
    StagedOutput staged(destination + ".ch-cache");
    std::ofstream marker(fs::u8path(staged.temporary_filename()), std::ios::binary);
    marker << cache_producer << '\n'
           << source_id(source) << '\n'
           << *digest << '\n'
           << fs::file_size(path) << '\n'
           << stamp.size << '\n'
           << stamp.modified << '\n'
           << source_id(configuration) << '\n';
    marker.close();
    if (marker)
      staged.commit();
  } catch (const std::exception &) {
    // Optional bookkeeping failure must never break an otherwise valid render. Without a
    // marker the copy is not trusted and is made again.
  }
}
class CacheImageLoader final : public ccl::OIIOImageLoader {
public:
  CacheImageLoader(const std::string &path, TextureCacheSettings cache, std::string configuration, int tile = 0)
      : ccl::OIIOImageLoader(path), tile_(tile), cache_(std::move(cache)), configuration_(std::move(configuration)) {}
  int get_tile_number() const override { return tile_; }
  std::string cache_path(const ccl::ImageLoaderParams &params) const {
    return cache_destination(original_filepath_, cache_.folder, params.colorspace, params.alpha_type);
  }
  // Same order as the engine's resolve_tx: an own fresh copy, then a directly usable source (.tx or tiled
  // file), then a new copy when generating. A stale or foreign copy is never read.
  bool load_metadata(ccl::ImageMetaData &metadata, const ccl::ImageLoaderParams &params,
                     ccl::Progress &progress) override {
    if (!params.use_texture_cache || original_filepath_.empty())
      return ccl::OIIOImageLoader::load_metadata(metadata, params, progress);
    texture_cache_filepath_.clear();
    const auto destination = cache_path(params);
    const bool safe = safe_cache_path(original_filepath_, destination, cache_.folder);
    if (safe && fresh_copy(original_filepath_, destination, configuration_) &&
        metadata.oiio_load_metadata(destination) && metadata.is_tx_file) {
      texture_cache_filepath_ = destination;
      return true;
    }
    if (metadata.oiio_load_metadata(original_filepath_) && metadata.is_tx_file) {
      texture_cache_filepath_ = original_filepath_;
      return true;
    }
    if (params.auto_texture_cache && safe && generate(destination, params, progress))
      texture_cache_filepath_ = destination;
    if (!metadata.oiio_load_metadata(get_filepath())) {
      ++params.load_failure_num;
      return false;
    }
    return true;
  }

private:
  bool generate(const std::string &destination, const ccl::ImageLoaderParams &params, ccl::Progress &progress) {
    std::error_code error;
    // Replace only a copy this renderer made for this image; anything else stays untouched.
    if (fs::exists(fs::symlink_status(fs::u8path(destination), error)) && !owned_copy(original_filepath_, destination))
      return false;
    const auto stamp = source_stamp(original_filepath_);
    if (!stamp || !prepare_cache_folder(original_filepath_, destination, cache_.folder, cache_)) {
      ++params.tx_failure_num;
      return false;
    }
    progress.set_status("Generating tx cache | " + path_text(fs::u8path(original_filepath_).filename()), "");
    const bool generated =
        ccl::make_tx(original_filepath_, destination, params.colorspace, params.alpha_type, ccl::IMAGE_FORMAT_PLAIN);
    report_generation(destination, generated, cache_);
    if (!generated) {
      ++params.tx_failure_num;
      return false;
    }
    record_generated_cache(original_filepath_, destination, cache_.folder, *stamp, configuration_);
    return true;
  }
  int tile_{};
  TextureCacheSettings cache_;
  std::string configuration_;
};
class OwnedImageLoader final : public ccl::ImageLoader {
public:
  explicit OwnedImageLoader(std::shared_ptr<const TextureImageData> image,
                            OCIO_NAMESPACE::ConstCPUProcessorRcPtr processor = {})
      : image_(std::move(image)), processor_(std::move(processor)) {}
  bool load_metadata(ccl::ImageMetaData &metadata, const ccl::ImageLoaderParams &, ccl::Progress &) override {
    metadata.width = image_->width;
    metadata.height = image_->height;
    metadata.channels = image_->channels;
    metadata.type = image_->channels == 1 && !processor_ ? ccl::IMAGE_DATA_TYPE_FLOAT : ccl::IMAGE_DATA_TYPE_FLOAT4;
    metadata.is_compressible_as_srgb = false;
    metadata.is_unassociated_alpha = image_->unassociated_alpha;
    return true;
  }
  bool load_pixels(const ccl::ImageMetaData &metadata, void *target) override {
    if (metadata.width != image_->width || metadata.height != image_->height || metadata.channels != image_->channels)
      throw std::logic_error("Owned image metadata changed during engine loading");
    std::memcpy(target, image_->pixels.data(), image_->pixels.size() * sizeof(float));
    metadata.conform_pixels(target);
    convert(metadata, target, processor_);
    return true;
  }
  ccl::string name() const override { return image_->source; }
  bool equals(const ccl::ImageLoader &other) const override {
    const auto *owned = dynamic_cast<const OwnedImageLoader *>(&other);
    return owned && image_->source == owned->image_->source && image_->revision == owned->image_->revision &&
           processor_ == owned->processor_;
  }

  static void convert(const ccl::ImageMetaData &metadata, void *target,
                      const OCIO_NAMESPACE::ConstCPUProcessorRcPtr &processor) {
    if (!processor)
      return;
    auto *pixels = static_cast<float *>(target);
    const bool rgba = metadata.is_rgba();
    const bool associated = rgba && !metadata.ignore_alpha && !metadata.is_channel_packed;
    // RGB-only blocks let OCIO vectorize without ever transforming coverage.
    // Bounded scratch also avoids another full decoded image allocation.
    constexpr std::int64_t block_size = 4096;
    std::array<float, block_size * 3> rgb;
    const auto count = metadata.width * metadata.height;
    for (std::int64_t offset = 0; offset < count; offset += block_size) {
      const auto block = std::min(block_size, count - offset);
      for (std::int64_t i = 0; i < block; ++i) {
        const auto *pixel = pixels + (offset + i) * (rgba ? 4 : 1);
        // Match stock conversion: zero/negative coverage may carry additive RGB.
        const float alpha = associated && pixel[3] > 0.f ? pixel[3] : 1.f;
        for (int c = 0; c < 3; ++c)
          rgb[i * 3 + c] = pixel[rgba ? c : 0] / alpha;
      }
      OCIO_NAMESPACE::PackedImageDesc image(rgb.data(), long(block), 1, 3);
      processor->apply(image);
      for (std::int64_t i = 0; i < block; ++i) {
        auto *pixel = pixels + (offset + i) * (rgba ? 4 : 1);
        const float alpha = associated && pixel[3] > 0.f ? pixel[3] : 1.f;
        for (int c = 0; c < (rgba ? 3 : 1); ++c)
          pixel[c] = std::isfinite(rgb[i * 3 + c]) ? rgb[i * 3 + c] * alpha : 0.f;
      }
    }
  }

private:
  std::shared_ptr<const TextureImageData> image_;
  OCIO_NAMESPACE::ConstCPUProcessorRcPtr processor_;
};
// Lazy float loading keeps file ownership in Cycles while making portable
// source spaces a host-side conversion. Ordinary named spaces use the stock
// tiled/cache loader. These exceptional inputs never alter the OCIO config.
class PortableImageLoader final : public ccl::OIIOImageLoader {
public:
  PortableImageLoader(std::string path, std::string revision, int tile,
                      OCIO_NAMESPACE::ConstCPUProcessorRcPtr processor, TextureCacheSettings cache,
                      std::string configuration)
      : ccl::OIIOImageLoader(path), path_(std::move(path)), revision_(std::move(revision)), tile_(tile),
        processor_(std::move(processor)), output_space_(color_policy().working_space),
        output_id_(color_policy().output_interop_id), cache_(std::move(cache)),
        configuration_(std::move(configuration)) {}
  // "<image file name>.portable-<conversion fingerprint>.tx". The source revision is not part of the name:
  // a changed image replaces its copy, which records the revision it was made from.
  std::string cache_path(const ccl::ImageLoaderParams &params) const {
    const auto directory = cache_directory(path_, cache_.folder);
    ccl::MD5Hash hash;
    hash.append("portable-input/2");
    hash.append(processor_->getCacheID());
    hash.append(std::to_string(int(params.alpha_type)));
    hash.append("configuration:" + configuration_);
    if (!cache_.folder.empty())
      hash.append("filepath:" + relative_source(path_, directory));
    return path_text(directory /
                     fs::u8path(path_text(fs::u8path(path_).filename()) + ".portable-" + hash.get_hex() + ".tx"));
  }
  bool load_metadata(ccl::ImageMetaData &metadata, const ccl::ImageLoaderParams &params, ccl::Progress &) override {
    if (params.use_texture_cache) {
      // Only consult our conversion namespace. A stock derivative or source
      // .tx with the same basename has not necessarily had this transform.
      texture_cache_filepath_ = cache_path(params);
      const bool safe = safe_cache_path(path_, texture_cache_filepath_, cache_.folder);
      if (auto input = safe ? OIIO::ImageInput::open(texture_cache_filepath_) : nullptr) {
        const auto &spec = input->spec();
        const bool valid = spec.get_string_attribute("cycles_houdini:input_revision") == revision_ &&
                           spec.get_string_attribute("cycles_houdini:input_processor") == processor_->getCacheID() &&
                           spec.get_int_attribute("cycles_houdini:input_alpha", -1) == int(params.alpha_type);
        input->close();
        if (valid && metadata.oiio_load_metadata(texture_cache_filepath_) && metadata.is_tx_file)
          return true;
      }
      // Replace only a copy this renderer made for this image; anything else stays untouched.
      const auto replaceable = [&] {
        std::error_code error;
        return !fs::exists(fs::symlink_status(fs::u8path(texture_cache_filepath_), error)) ||
               owned_copy(path_, texture_cache_filepath_);
      };
      const auto stamp = source_stamp(path_);
      if (params.auto_texture_cache && safe && stamp && replaceable()) {
        auto source = metadata;
        if (!source.oiio_load_metadata(path_)) {
          ++params.load_failure_num;
          return false;
        }
        prepare_metadata(source);
        source.finalize(params.alpha_type);
        std::vector<float> pixels(std::size_t(source.width) * source.height * 4);
        if (source.oiio_load_pixels(path_, pixels.data(), false)) {
          source.conform_pixels(pixels.data());
          OwnedImageLoader::convert(source, pixels.data(), processor_);
          OIIO::ImageSpec spec(int(source.width), int(source.height), 4, OIIO::TypeDesc::FLOAT);
          spec.attribute("oiio:ColorSpace", output_space_);
          spec.attribute("colorInteropID", output_id_);
          spec.attribute("oiio:UnassociatedAlpha", 0);
          spec.attribute("cycles_houdini:input_revision", revision_);
          spec.attribute("cycles_houdini:input_processor", processor_->getCacheID());
          spec.attribute("cycles_houdini:input_alpha", int(params.alpha_type));
          OIIO::ImageBuf buffer(spec, pixels.data());
          OIIO::ImageSpec options;
          options.set_format(OIIO::TypeDesc::FLOAT);
          options.tile_width = options.tile_height = 64;
          options.tile_depth = 1;
          options.attribute("maketx:fileformatname", "openexr");
          options.attribute("maketx:verbose", 0);
          options.attribute("maketx:filtername", "box");
          bool generated = false;
          try {
            if (prepare_cache_folder(path_, texture_cache_filepath_, cache_.folder, cache_)) {
              StagedOutput staged(texture_cache_filepath_);
              generated = OIIO::ImageBufAlgo::make_texture(OIIO::ImageBufAlgo::MakeTxTexture, buffer,
                                                           staged.temporary_filename(), options) &&
                          staged.commit();
              report_generation(texture_cache_filepath_, generated, cache_);
            }
          } catch (const std::runtime_error &) {
            // Cache I/O is optional, including mkdir/reservation/publication
            // failures on read-only folders. Source conversion below
            // remains authoritative and never depends on cache writability.
            report_generation(texture_cache_filepath_, false, cache_);
          }
          if (generated) {
            record_generated_cache(path_, texture_cache_filepath_, cache_.folder, *stamp, configuration_);
            if (metadata.oiio_load_metadata(texture_cache_filepath_))
              return true;
          }
        }
        ++params.tx_failure_num;
      }
    }
    texture_cache_filepath_.clear();
    if (!metadata.oiio_load_metadata(path_)) {
      ++params.load_failure_num;
      return false;
    }
    prepare_metadata(metadata);
    return true;
  }
  void prepare_metadata(ccl::ImageMetaData &metadata) const {
    // A grayscale source can become chromatic after a primaries conversion.
    metadata.type = ccl::IMAGE_DATA_TYPE_FLOAT4;
    metadata.colorspace = ccl::u_colorspace_scene_linear;
    metadata.is_compressible_as_srgb = false;
    metadata.has_tiles_and_mipmaps = false;
    metadata.tile_size = 0;
    metadata.is_tx_file = false;
    metadata.tile_need_conform = true;
    metadata.average_color = ccl::zero_float4();
  }
  bool load_pixels(const ccl::ImageMetaData &metadata, void *target) override {
    auto input = metadata;
    if (!texture_cache_filepath_.empty())
      input.is_unassociated_alpha = false; // Derived pixels were associated before encoding.
    if (!ccl::OIIOImageLoader::load_pixels(input, target))
      return false;
    if (texture_cache_filepath_.empty())
      OwnedImageLoader::convert(metadata, target, processor_);
    return true;
  }
  bool load_pixels_tile(const ccl::ImageMetaData &metadata, int miplevel, std::int64_t x, std::int64_t y,
                        std::int64_t width, std::int64_t height, std::int64_t x_stride, std::int64_t y_stride,
                        std::int64_t padding, ccl::ExtensionType extension, std::uint8_t *pixels) override {
    auto input = metadata;
    input.is_unassociated_alpha = false;
    return ccl::OIIOImageLoader::load_pixels_tile(input, miplevel, x, y, width, height, x_stride, y_stride, padding,
                                                  extension, pixels);
  }
  ccl::string name() const override { return path_; }
  int get_tile_number() const override { return tile_; }
  bool equals(const ccl::ImageLoader &other) const override {
    const auto *value = dynamic_cast<const PortableImageLoader *>(&other);
    return value && path_ == value->path_ && revision_ == value->revision_ && tile_ == value->tile_ &&
           std::string(processor_->getCacheID()) == value->processor_->getCacheID();
  }

private:
  std::string path_, revision_;
  int tile_{};
  OCIO_NAMESPACE::ConstCPUProcessorRcPtr processor_;
  std::string output_space_, output_id_;
  TextureCacheSettings cache_;
  std::string configuration_;
};
} // namespace
void convert_texture_pixels(const ccl::ImageMetaData &metadata, void *pixels,
                            const OCIO_NAMESPACE::ConstCPUProcessorRcPtr &processor) {
  OwnedImageLoader::convert(metadata, pixels, processor);
}
std::vector<TextureCachePayload> texture_cache_items(const ShaderGraphData &data, const TextureInputPolicy &policy,
                                                     ShaderContext context, const std::vector<AovDefinition> &aovs,
                                                     const std::string &folder) {
  ShaderGraphRequirements requirements;
  const auto graph = prepare_shader_graph(data, requirements, policy, aovs, context);
  std::vector<TextureCachePayload> result;
  for (const auto &asset : requirements.textures) {
    if (asset.memory_image)
      continue;
    if (!asset.failure_revision.empty()) {
      result.push_back({asset, asset.filename, "", folder, 0});
      continue;
    }
    ccl::ImageAlphaType alpha = ccl::IMAGE_ALPHA_AUTO;
    for (auto *node : graph->nodes)
      if (node->name.string() == asset.shader_node) {
        if (const auto *image = dynamic_cast<ccl::ImageTextureNode *>(node))
          alpha = image->image_params().alpha_type;
        else if (const auto *environment = dynamic_cast<ccl::EnvironmentTextureNode *>(node))
          alpha = environment->image_params().alpha_type;
      }
    std::atomic<int> load_failures{}, tx_failures{};
    ccl::ImageLoaderParams params{true,  false,         "",         false, ccl::ustring(asset.colorspace),
                                  alpha, load_failures, tx_failures};
    const TextureCacheSettings cache{folder, {}};
    for (const auto &file : asset.files) {
      std::string destination;
      if (asset.input_processor) {
        PortableImageLoader loader(file.path, asset.revision, 0, asset.input_processor, cache,
                                   asset.color_configuration);
        destination = loader.cache_path(params);
      } else {
        // A source .tx or tiled file is used as it is and needs no copy.
        ccl::ImageMetaData metadata;
        if (!(metadata.oiio_load_metadata(file.path) && metadata.is_tx_file))
          destination = cache_destination(file.path, folder, params.colorspace, alpha);
      }
      result.push_back(
          {asset, file.path, safe_cache_path(file.path, destination, folder) ? destination : "", folder, int(alpha)});
    }
  }
  return result;
}
void generate_texture_cache_item(const TextureCachePayload &item) {
  if (!safe_cache_path(item.source, item.destination, item.folder))
    throw std::invalid_argument("Unsafe generated texture cache destination");
  std::atomic<int> load_failures{}, tx_failures{};
  ccl::ImageLoaderParams params{
      true,          true,       "", false, ccl::ustring(item.asset.colorspace), ccl::ImageAlphaType(item.alpha_type),
      load_failures, tx_failures};
  ccl::ImageMetaData metadata;
  ccl::Progress progress;
  const TextureCacheSettings cache{item.folder, std::make_shared<TextureCacheReport>()};
  bool loaded;
  if (item.asset.input_processor) {
    PortableImageLoader loader(item.source, item.asset.revision, 0, item.asset.input_processor, cache,
                               item.asset.color_configuration);
    loaded = loader.load_metadata(metadata, params, progress);
  } else {
    CacheImageLoader loader(item.source, cache, item.asset.color_configuration);
    loaded = loader.load_metadata(metadata, params, progress);
  }
  const auto folder = path_text(fs::u8path(item.destination).parent_path());
  for (const auto &unwritable : cache.report->unwritable_folders())
    throw std::runtime_error("Texture cache folder cannot be created or written: " + unwritable);
  if (!loaded || load_failures || tx_failures || !metadata.is_tx_file ||
      !fs::is_regular_file(fs::u8path(item.destination)))
    throw std::runtime_error("Could not generate texture cache in " + folder + ": " + item.source);
}
std::vector<TextureCachePlanItem> texture_cache_plan(const OwnedSceneSnapshot &snapshot, const std::string &folder) {
  if (!folder.empty() && (folder.find('\0') != std::string::npos || !fs::u8path(folder).is_absolute()))
    throw std::invalid_argument("Texture cache folder must be an absolute path: " + folder);
  if (render_color_identity() != snapshot.color->policy().render_policy_id)
    throw std::invalid_argument("Color configuration changed; recapture textures");
  const auto policy = snapshot_texture_policy(snapshot.textures);
  const auto &state = *snapshot.state;
  const auto aovs = state.aovs.value_or(std::vector<AovDefinition>{});
  std::vector<TextureCachePlanItem> result;
  std::set<std::pair<std::string, std::string>> seen;
  const auto append = [&](const ShaderGraphData &graph, ShaderContext context) {
    for (auto &item : texture_cache_items(graph, policy, context, aovs, folder)) {
      if (!seen.emplace(item.source, item.destination).second)
        continue;
      auto payload = std::make_shared<TextureCachePayload>(std::move(item));
      const auto directory = path_text(cache_directory(payload->source, folder));
      result.push_back({payload->source, payload->destination, directory, std::move(payload)});
    }
  };
  for (const auto &[key, material] : state.materials) {
    if (material.graph)
      append(*material.graph, ShaderContext::Surface);
    for (const auto &sample : material.displacement_samples)
      append(sample, ShaderContext::Surface);
  }
  if (state.world && state.world->graph)
    append(*state.world->graph, ShaderContext::World);
  for (const auto &[key, light] : state.lights)
    if (light.graph)
      append(*light.graph, ShaderContext::Light);
  return result;
}
void generate_texture_cache(const TextureCachePlanItem &plan, const TextureInputPolicy &policy) {
  if (!plan.payload || plan.source != plan.payload->source || plan.destination != plan.payload->destination)
    throw std::invalid_argument("Invalid owned texture cache plan");
  const auto &item = *plan.payload;
  if (texture_asset_changed(item.asset, policy)) {
    // A "cycles_tx" folder beside the images changes the discovery directory mtime. Rebuild
    // the source ledger to distinguish our own output from changed/new UDIMs.
    const auto fresh =
        prepare_texture_asset(item.asset.filename, item.asset.auto_input ? "auto" : item.asset.display_colorspace,
                              item.asset.discovery_directory.empty() ? item.asset.tiles : std::vector<int>{}, policy);
    if (fresh.revision != item.asset.revision)
      throw std::invalid_argument("Texture changed; generate a fresh cache plan");
  }
  generate_texture_cache_item(item);
}
namespace {
// True when no tile of a UDIM set has a copy that the stock loader could read although it is not fresh
// (another OCIO configuration, a changed image with the same modification time, or a foreign file).
bool stock_tiles_usable(const TextureAsset &texture, const ccl::ImageParams &parameters,
                        const TextureCacheSettings &cache) {
  for (const auto &file : texture.files) {
    const auto destination = cache_destination(file.path, cache.folder, parameters.colorspace, parameters.alpha_type);
    std::error_code error;
    if (!fs::exists(fs::symlink_status(fs::u8path(destination), error)))
      continue;
    if (!safe_cache_path(file.path, destination, cache.folder) ||
        !fresh_copy(file.path, destination, texture.color_configuration))
      return false;
  }
  return true;
}
} // namespace
void install_memory_images(ccl::Scene &scene, ccl::ShaderGraph &graph, const ShaderGraphRequirements &requirements,
                           const TextureCacheSettings &cache) {
  for (const auto &texture : requirements.textures) {
    if (!texture.failure_revision.empty())
      continue;
    // With the cache on, every file texture uses the loaders above, so copies are found in the session's
    // cache folder and only fresh ones are read. Without it the stock loader reads the images as they are.
    if (!texture.memory_image && !texture.input_processor && !scene.image_manager->get_use_texture_cache())
      continue;
    ccl::ShaderNode *target = nullptr;
    for (auto *node : graph.nodes)
      if (node->name.string() == texture.shader_node) {
        target = node;
        break;
      }
    if (!target)
      throw std::logic_error("Owned image has no corresponding prepared shader node");
    ccl::ImageSlotTextureNode *slot = nullptr;
    ccl::ImageParams parameters;
    if (auto *node = dynamic_cast<ccl::ImageTextureNode *>(target)) {
      slot = node;
      parameters = node->image_params();
    } else if (auto *node = dynamic_cast<ccl::EnvironmentTextureNode *>(target)) {
      slot = node;
      parameters = node->image_params();
    } else
      throw std::logic_error("Owned image points to an incompatible prepared shader node");
    const auto &configuration = texture.color_configuration;
    auto *image = dynamic_cast<ccl::ImageTextureNode *>(target);
    if (image && !texture.memory_image && !texture.input_processor && !texture.tiles.empty() &&
        !scene.image_manager->get_auto_texture_cache() && stock_tiles_usable(texture, parameters, cache)) {
      // Without generation a UDIM set stays with the stock loader, which loads only the tiles a mesh uses in
      // final renders. Its folder-only lookup finds the copies under the engine's names; every copy present
      // was checked to be fresh above, so a stale copy cannot be read.
      image->cache_namespace = cache.folder.empty() ? "cycles_tx" : cache.folder;
      continue;
    }
    if (texture.memory_image)
      slot->handle = scene.image_manager->add_image(
          ccl::make_unique<OwnedImageLoader>(texture.memory_image, texture.input_processor), parameters);
    else if (!texture.input_processor && texture.tiles.empty())
      slot->handle = scene.image_manager->add_image(
          ccl::make_unique<CacheImageLoader>(texture.filename, cache, configuration), parameters, false);
    else if (!texture.input_processor) {
      ccl::vector<ccl::unique_ptr<ccl::ImageLoader>> loaders;
      for (std::size_t index = 0; index < texture.files.size(); ++index)
        loaders.push_back(ccl::make_unique<CacheImageLoader>(texture.files[index].path, cache, configuration,
                                                             texture.tiles.empty() ? 0 : texture.tiles.at(index)));
      slot->handle = scene.image_manager->add_image(std::move(loaders), parameters);
    } else if (texture.tiles.empty())
      slot->handle = scene.image_manager->add_image(
          ccl::make_unique<PortableImageLoader>(texture.filename, texture.revision, 0, texture.input_processor, cache,
                                                configuration),
          parameters);
    else {
      ccl::vector<ccl::unique_ptr<ccl::ImageLoader>> loaders;
      for (std::size_t i = 0; i < texture.tiles.size(); ++i)
        loaders.push_back(ccl::make_unique<PortableImageLoader>(texture.files.at(i).path, texture.revision,
                                                                texture.tiles[i], texture.input_processor, cache,
                                                                configuration));
      slot->handle = scene.image_manager->add_image(std::move(loaders), parameters);
    }
  }
}
} // namespace cycles_houdini
