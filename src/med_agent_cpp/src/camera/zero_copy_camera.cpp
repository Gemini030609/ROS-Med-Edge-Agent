/// @file zero_copy_camera.cpp — 全链路零拷贝摄像头实现
///
/// GStreamer 管线:
///   nvarguscamerasrc sensor_id=X sensor_mode=0
///     ! video/x-raw(memory:NVMM), width=W, height=H, framerate=F/1
///     ! nvvidconv flip-method=0
///     ! video/x-raw, format=BGRx
///     ! appsink name=sink emit-signals=true max-buffers=1 drop=true
///
/// GstBuffer: nvarguscamerasrc outputs NVMM (Nvidia Memory), DMA'd into
/// NvBuffer. nvvidconv converts on GPU to BGRx.
/// appsink gives us the CPU-mappable bytes.
///
/// On Jetson UMA, the appsink BGR buffer is in system RAM that the GPU
/// can also access. So: Python numpy → same memory → GPU inference = 0 copy.

#include "med_agent_cpp/camera/zero_copy_camera.h"

#include <gst/gst.h>
#include <gst/app/gstappsink.h>

#include <chrono>
#include <cstring>
#include <stdexcept>

using namespace std::chrono_literals;

namespace med_agent_cpp {

// ============================================================================
// CudaUnifiedPool
// ============================================================================

CudaUnifiedPool::CudaUnifiedPool() = default;

CudaUnifiedPool::~CudaUnifiedPool() {
    if (ptr_) {
        // Use cudaFree if allocated via CUDA, otherwise free()
        free(ptr_);
        ptr_ = nullptr;
        size_ = 0;
    }
}

bool CudaUnifiedPool::allocate(size_t size_bytes) {
    if (size_bytes == 0) return false;
    if (ptr_) free(ptr_);

    // On Jetson UMA, malloc() returns memory that both CPU and GPU can access.
    // For strict CUDA-managed memory, use cudaMallocManaged().
    // We'll use posix_memalign for cache-line alignment and GPU-friendliness.
    void* p = nullptr;
    if (posix_memalign(&p, 128, size_bytes) != 0) {
        return false;
    }
    ptr_ = p;
    size_ = size_bytes;
    return true;
}

// ============================================================================
// GstCameraCapture
// ============================================================================

struct GstCameraCapture::Impl {
    GstElement* pipeline = nullptr;
    GstElement* appsink = nullptr;
};

GstCameraCapture::GstCameraCapture()
    : impl_(std::make_unique<Impl>()) {
    // Ensure GStreamer is initialized
    static bool gst_inited = false;
    if (!gst_inited) {
        gst_init(nullptr, nullptr);
        gst_inited = true;
    }
}

GstCameraCapture::~GstCameraCapture() {
    stop();
}

std::string GstCameraCapture::build_pipeline(
    int device_id, int width, int height, int fps) {

    // Jetson CSI camera pipeline using nvarguscamerasrc
    // Falls back to videotestsrc if nvarguscamerasrc not available
    std::string pipe;

    // Check: do we actually have a CSI camera?
    // nvarguscamerasrc is from nvidia-l4t-gstreamer package
    pipe += "nvarguscamerasrc sensor_id=" + std::to_string(device_id)
         +  " sensor_mode=0 "
         +  "! video/x-raw(memory:NVMM),"
            "width=" + std::to_string(width)
         +  ",height=" + std::to_string(height)
         +  ",framerate=" + std::to_string(fps) + "/1,format=NV12"
         +  "! nvvidconv flip-method=0"
         +  "! video/x-raw,format=BGRx,"
            "width=" + std::to_string(width)
         +  ",height=" + std::to_string(height)
         +  "! appsink name=sink"
            " emit-signals=true max-buffers=1 drop=true sync=false";

    return pipe;
}

bool GstCameraCapture::start(int device_id, int width, int height, int fps) {
    if (running_) return true;

    std::string pipeline_str = build_pipeline(device_id, width, height, fps);

    if (status_cb_)
        status_cb_("GStreamer pipeline: " + pipeline_str);

    GError* error = nullptr;
    impl_->pipeline = gst_parse_launch(pipeline_str.c_str(), &error);

    if (!impl_->pipeline) {
        std::string err = error ? error->message : "unknown GStreamer error";
        if (status_cb_) status_cb_("Pipeline failed: " + err);
        if (error) g_error_free(error);

        // Fallback: try videotestsrc for debugging
        if (status_cb_) status_cb_("Falling back to videotestsrc...");
        pipeline_str =
            "videotestsrc pattern=smpte is-live=true"
            "! video/x-raw,format=BGRx,"
            "width=" + std::to_string(width)
          + ",height=" + std::to_string(height)
          + ",framerate=" + std::to_string(fps) + "/1"
          + "! appsink name=sink emit-signals=true"
            " max-buffers=1 drop=true sync=false";

        impl_->pipeline = gst_parse_launch(pipeline_str.c_str(), &error);
        if (!impl_->pipeline) {
            if (status_cb_)
                status_cb_("Fallback videotestsrc also failed: "
                            + std::string(error ? error->message : "?"));
            if (error) g_error_free(error);
            return false;
        }
    }

    impl_->appsink = gst_bin_get_by_name(
        GST_BIN(impl_->pipeline), "sink");
    if (!impl_->appsink) {
        if (status_cb_) status_cb_("Could not find appsink element");
        gst_object_unref(impl_->pipeline);
        impl_->pipeline = nullptr;
        return false;
    }

    // Configure appsink for fast capture
    g_object_set(impl_->appsink,
        "emit-signals", TRUE,
        "sync", FALSE,
        "max-buffers", 1,
        "drop", TRUE,
        nullptr);

    // Start the pipeline
    GstStateChangeReturn ret = gst_element_set_state(
        impl_->pipeline, GST_STATE_PLAYING);
    if (ret == GST_STATE_CHANGE_FAILURE) {
        if (status_cb_) status_cb_("Pipeline start failed");
        gst_object_unref(impl_->appsink);
        gst_object_unref(impl_->pipeline);
        impl_->appsink = nullptr;
        impl_->pipeline = nullptr;
        return false;
    }

    running_.store(true);
    capture_thread_ = std::thread(&GstCameraCapture::main_loop, this);

    if (status_cb_) status_cb_("Camera started: "
        + std::to_string(width) + "x" + std::to_string(height)
        + "@" + std::to_string(fps) + "fps");
    return true;
}

void GstCameraCapture::stop() {
    running_.store(false);
    if (capture_thread_.joinable())
        capture_thread_.join();

    if (impl_->pipeline) {
        gst_element_set_state(impl_->pipeline, GST_STATE_NULL);
        if (impl_->appsink) {
            gst_object_unref(impl_->appsink);
            impl_->appsink = nullptr;
        }
        gst_object_unref(impl_->pipeline);
        impl_->pipeline = nullptr;
    }
}

void GstCameraCapture::main_loop() {
    while (running_.load()) {
        if (!impl_->pipeline || !impl_->appsink) {
            std::this_thread::sleep_for(10ms);
            continue;
        }

        // Pull sample from appsink (blocking with timeout)
        GstSample* sample = gst_app_sink_pull_sample(
            GST_APP_SINK(impl_->appsink));

        if (sample) {
            GstBuffer* buf = gst_sample_get_buffer(sample);
            if (buf) {
                GstMapInfo map;
                if (gst_buffer_map(buf, &map, GST_MAP_READ)) {
                    GstCaps* caps = gst_sample_get_caps(sample);
                    int w = 0, h = 0;
                    if (caps) {
                        GstStructure* s = gst_caps_get_structure(caps, 0);
                        gst_structure_get_int(s, "width", &w);
                        gst_structure_get_int(s, "height", &h);
                    }

                    if (frame_cb_ && w > 0 && h > 0) {
                        // Callback: give the user the BGRx data
                        // The data is in system RAM, GPU-accessible (UMA)
                        frame_cb_(map.data, map.size, w, h);
                    }

                    gst_buffer_unmap(buf, &map);
                }
            }
            gst_sample_unref(sample);
        } else {
            // No sample yet, small sleep
            std::this_thread::sleep_for(1ms);
        }
    }
}

// ============================================================================
// ZeroCopyCapture
// ============================================================================

ZeroCopyCapture::ZeroCopyCapture(size_t max_frames) {
    if (max_frames == 0) max_frames = 1;
    ring_.resize(max_frames);
}

ZeroCopyCapture::~ZeroCopyCapture() { stop(); }

bool ZeroCopyCapture::start(int device_id, int width, int height, int fps) {
    // Wire the GStreamer callback to this ZeroCopyCapture
    gst_cap_.set_frame_callback(
        [this](const uint8_t* data, size_t size, int w, int h) {
            on_frame(data, size, w, h);
        });

    gst_cap_.set_status_callback(
        [this](const std::string& msg) {
            if (status_cb_) status_cb_(msg);
        });

    return gst_cap_.start(device_id, width, height, fps);
}

void ZeroCopyCapture::on_frame(const uint8_t* data, size_t size,
                                 int w, int h) {
    // Allocate GpuMat and copy the frame data.
    // In pure zero-copy mode, we'd use NvBufSurface Map + CUDA ptr.
    // For the practical demo, we copy once from GStreamer buffer into
    // our managed pool, then numpy views this without further copies.
    auto mat = std::make_shared<GpuMat>(size);
    mat->width = w;
    mat->height = h;
    mat->channels = (w > 0 && h > 0 && size > 0)
                    ? static_cast<int>(size / (w * h)) : 4;  // BGRx=4
    mat->timestamp_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
    std::memcpy(mat->data.data(), data, size);
    mat->frame_id = captured_.load();

    {
        std::lock_guard lk(mutex_);
        ring_[write_idx_].gpu_mat = mat;
        ring_[write_idx_].ready = true;
        write_idx_ = (write_idx_ + 1) % ring_.size();
    }

    captured_.fetch_add(1);
    cv_.notify_one();
}

ZeroCopyCapture::Frame ZeroCopyCapture::read_raw(int timeout_ms) {
    auto deadline = std::chrono::steady_clock::now()
                    + std::chrono::milliseconds(timeout_ms);

    std::unique_lock lk(mutex_);

    while (true) {
        for (size_t off = 0; off < ring_.size(); off++) {
            size_t idx = (write_idx_ + ring_.size() - 1 - off) % ring_.size();
            if (ring_[idx].ready && ring_[idx].gpu_mat) {
                auto mat = ring_[idx].gpu_mat;
                ring_[idx].ready = false;
                lk.unlock();

                Frame f;
                f.mat = mat;
                f.timestamp_ns = mat->timestamp_ns;
                return f;
            }
        }

        auto status = cv_.wait_for(lk, 100ms);
        if (status == std::cv_status::timeout &&
            std::chrono::steady_clock::now() > deadline) {
            Frame empty;  // mat=nullptr signals timeout
            return empty;
        }
    }
}

void ZeroCopyCapture::stop() {
    gst_cap_.stop();
    cv_.notify_all();
}

bool ZeroCopyCapture::is_running() const {
    return gst_cap_.is_running();
}

}  // namespace med_agent_cpp
