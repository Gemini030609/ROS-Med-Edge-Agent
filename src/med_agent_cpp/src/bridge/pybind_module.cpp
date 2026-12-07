#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <pybind11/numpy.h>
#include <pybind11/functional.h>
#include <pybind11/gil.h>

#include "med_agent_cpp/audio/audio_capture.h"
#include "med_agent_cpp/audio/audio_playback.h"
#include "med_agent_cpp/audio/vad_processor.h"
#include "med_agent_cpp/audio/alsa_mmap_player.h"
#include "med_agent_cpp/common/audio_types.h"
#include "med_agent_cpp/context/runtime_context.h"
#include "med_agent_cpp/context/tool_event_bus.h"
#include "med_agent_cpp/asr/vosk_engine.h"
#include "med_agent_cpp/loan_bridge/loan_bridge.h"
#include "med_agent_cpp/camera/zero_copy_camera.h"

namespace py = pybind11;
using namespace med_agent_cpp;

PYBIND11_MODULE(med_agent_cpp_pybind, m) {
    m.doc() = "C++ audio capture/VAD/playback for med-agent";

    // ---- DeviceInfo ----
    py::class_<DeviceInfo>(m, "DeviceInfo")
        .def(py::init<>())
        .def_readonly("index", &DeviceInfo::index)
        .def_readonly("name", &DeviceInfo::name)
        .def_readonly("max_input_channels", &DeviceInfo::max_input_channels)
        .def_readonly("max_output_channels", &DeviceInfo::max_output_channels)
        .def_readonly("default_sample_rate", &DeviceInfo::default_sample_rate)
        .def_readonly("is_default_input", &DeviceInfo::is_default_input)
        .def_readonly("is_default_output", &DeviceInfo::is_default_output)
        .def("__repr__", [](const DeviceInfo& d) {
            return "<DeviceInfo index=" + std::to_string(d.index) +
                   " name='" + d.name + "'>";
        });

    // ---- AudioFormat ----
    py::class_<AudioFormat>(m, "AudioFormat")
        .def(py::init<>())
        .def_readwrite("sample_rate", &AudioFormat::sample_rate)
        .def_readwrite("channels", &AudioFormat::channels)
        .def_readwrite("bits_per_sample", &AudioFormat::bits_per_sample)
        .def_readwrite("frame_duration_ms", &AudioFormat::frame_duration_ms)
        .def_property_readonly("frame_size", &AudioFormat::frame_size)
        .def_property_readonly("bytes_per_frame", &AudioFormat::bytes_per_frame);

    // ---- AudioBuffer ----
    py::class_<AudioBuffer>(m, "AudioBuffer", py::buffer_protocol())
        .def(py::init<size_t, int, int>(),
             py::arg("total_samples") = 0,
             py::arg("sample_rate") = 16000,
             py::arg("channels") = 1)
        .def_readwrite("sample_rate", &AudioBuffer::sample_rate)
        .def_readwrite("channels", &AudioBuffer::channels)
        .def_property_readonly("num_samples", &AudioBuffer::size)
        .def("save_wav", &AudioBuffer::save_wav, py::arg("path"))
        .def("append", [](AudioBuffer& self, py::array_t<int16_t, py::array::c_style> arr) {
            py::buffer_info buf = arr.request();
            self.append(static_cast<const int16_t*>(buf.ptr), buf.size);
        }, py::arg("samples"))
        .def("__len__", &AudioBuffer::size)
        .def_buffer([](AudioBuffer& b) -> py::buffer_info {
            return py::buffer_info(
                b.data(),
                sizeof(int16_t),
                py::format_descriptor<int16_t>::format(),
                1,
                { b.size() },
                { sizeof(int16_t) }
            );
        });

    // ---- VADProcessor ----
    py::class_<VADProcessor>(m, "VADProcessor")
        .def(py::init<int>(), py::arg("mode") = 1)
        .def("is_speech", [](VADProcessor& v, py::array_t<int16_t, py::array::c_style> arr, int sr) {
            py::buffer_info buf = arr.request();
            return v.is_speech(static_cast<const int16_t*>(buf.ptr), buf.size, sr);
        }, py::arg("frame"), py::arg("sample_rate") = 16000)
        .def_property_readonly("is_valid", &VADProcessor::is_valid);

    // ---- AudioCapturer ----
    py::class_<AudioCapturer>(m, "AudioCapturer")
        .def(py::init<const AudioFormat&>(),
             py::arg("format") = AudioFormat{})
        .def("open", &AudioCapturer::open, py::arg("device_index") = -1)
        .def("close", &AudioCapturer::close)
        .def("is_open", &AudioCapturer::is_open)
        .def("capture_speech_segment", &AudioCapturer::capture_speech_segment,
             py::arg("silence_duration_sec") = 1.0f,
             py::arg("max_duration_sec") = 30)
        .def("read_frame", [](AudioCapturer& self) -> py::object {
            std::vector<int16_t> frame;
            bool is_speech = false;
            if (!self.read_frame(frame, is_speech))
                return py::none();
            return py::make_tuple(
                py::array_t<int16_t>({static_cast<ssize_t>(frame.size())}, frame.data()),
                is_speech);
        })
        .def("read_frame_bytes", [](AudioCapturer& self) -> py::object {
            // Zero-copy audio: returns raw bytes + VAD flag.
            // Saves one copy vs read_frame() → numpy → tobytes().
            std::vector<int16_t> frame;
            bool is_speech = false;
            if (!self.read_frame(frame, is_speech))
                return py::none();
            return py::make_tuple(
                py::bytes(reinterpret_cast<const char*>(frame.data()),
                          frame.size() * sizeof(int16_t)),
                is_speech);
        })
        .def("set_vad_mode", &AudioCapturer::set_vad_mode)
        .def("set_status_callback", &AudioCapturer::set_status_callback)
        .def_static("enumerate_devices", &AudioCapturer::enumerate_devices)
        .def_static("default_input_device", &AudioCapturer::default_input_device);

    // ---- AudioPlayback ----
    py::class_<AudioPlayback>(m, "AudioPlayback")
        .def(py::init<int, int>(),
             py::arg("sample_rate") = 22050,
             py::arg("channels") = 1)
        .def("open", &AudioPlayback::open,
             py::arg("preferred_device") = "")
        .def("close", &AudioPlayback::close)
        .def("is_open", &AudioPlayback::is_open)
        .def("play_wav_file", &AudioPlayback::play_wav_file,
             py::call_guard<py::gil_scoped_release>())
        .def("play_samples", [](AudioPlayback& self,
                                py::array_t<int16_t, py::array::c_style> arr,
                                int sample_rate) -> bool {
            py::buffer_info buf = arr.request();
            py::gil_scoped_release release;
            return self.play_samples(static_cast<const int16_t*>(buf.ptr),
                                     buf.size,
                                     sample_rate > 0 ? sample_rate : self.sample_rate());
        }, py::arg("samples"), py::arg("sample_rate") = 0)
        .def("is_playing", &AudioPlayback::is_playing)
        .def_static("enumerate_output_devices", &AudioPlayback::enumerate_output_devices)
        .def_static("default_output_device", &AudioPlayback::default_output_device);

    // ---- AlsaMmapPlayer (zero-copy DMA playback, eliminates Pa_WriteStream copy) ----
    py::class_<AlsaMmapPlayer>(m, "AlsaMmapPlayer")
        .def(py::init<>())
        .def("open", &AlsaMmapPlayer::open,
             py::arg("device") = "hw:0,0",
             py::arg("sample_rate") = 22050,
             py::arg("channels") = 1,
             py::arg("buffer_time_us") = 100000,
             "Open ALSA device with mmap access mode. "
             "Uses 'hw:0,0' for USB audio device 0. "
             "The mmap access eliminates the PortAudio→ALSA intermediate buffer copy — "
             "PCM data goes directly from user memory into the hardware DMA ring buffer.")
        .def("close", &AlsaMmapPlayer::close)
        .def("is_open", &AlsaMmapPlayer::is_open)
        .def("write_mmap", [](AlsaMmapPlayer& self,
                               py::array_t<int16_t, py::array::c_style> samples) -> int {
            auto buf = samples.request();
            py::gil_scoped_release release;
            return self.write_mmap(
                static_cast<const int16_t*>(buf.ptr),
                buf.size);
        }, py::arg("samples"),
           "Write PCM directly to ALSA DMA buffer via mmap. "
           "ZERO intermediate copy — bypasses PortAudio's Pa_WriteStream path. "
           "Returns number of frames written, <0 on error.")
        .def_property_readonly("sample_rate", &AlsaMmapPlayer::sample_rate);

    // ---- RuntimeContext ----
    py::class_<RuntimeContext>(m, "RuntimeContext")
        .def(py::init<size_t>(),
             py::arg("max_memory_mb") = RuntimeContext::kDefaultMaxMemoryMB)
        .def("put", &RuntimeContext::put,
             py::arg("key"), py::arg("value"), py::arg("ttl_seconds") = 0)
        .def("get", &RuntimeContext::get)
        .def("remove", &RuntimeContext::remove)
        .def("exists", &RuntimeContext::exists)
        .def("get_or", &RuntimeContext::get_or,
             py::arg("key"), py::arg("default_val"))
        .def("replace", &RuntimeContext::replace,
             py::arg("key"), py::arg("expected"), py::arg("new_val"))
        .def("put_ns", &RuntimeContext::put_ns,
             py::arg("ns"), py::arg("key"), py::arg("value"),
             py::arg("ttl_seconds") = 0)
        .def("get_ns", &RuntimeContext::get_ns,
             py::arg("ns"), py::arg("key"))
        .def("list_ns", &RuntimeContext::list_ns,
             py::arg("ns"))
        .def("clear_ns", &RuntimeContext::clear_ns,
             py::arg("ns"))
        .def("ns_size", &RuntimeContext::ns_size,
             py::arg("ns"))
        .def("watch", &RuntimeContext::watch,
             py::arg("key_pattern"), py::arg("callback"))
        .def("unwatch", &RuntimeContext::unwatch,
             py::arg("watch_id"))
        .def_property_readonly("entry_count", &RuntimeContext::entry_count)
        .def_property_readonly("memory_bytes", &RuntimeContext::memory_bytes);

    // ---- ToolEvent ----
    py::class_<ToolEvent>(m, "ToolEvent")
        .def(py::init<>())
        .def_readonly("tool_name", &ToolEvent::tool_name)
        .def_readonly("payload", &ToolEvent::payload)
        .def_readonly("event_id", &ToolEvent::event_id)
        .def_readonly("result", &ToolEvent::result)
        .def_readonly("completed", &ToolEvent::completed)
        .def_readonly("success", &ToolEvent::success)
        .def("__repr__", [](const ToolEvent& e) {
            return "<ToolEvent " + e.tool_name + " id=" + e.event_id
                   + " ok=" + (e.success ? "true" : "false") + ">";
        });

    // ---- ToolStats ----
    py::class_<ToolEventBus::ToolStats>(m, "ToolStats")
        .def(py::init<>())
        .def_readonly("tool_name", &ToolEventBus::ToolStats::tool_name)
        .def_readonly("fired", &ToolEventBus::ToolStats::fired)
        .def_readonly("completed", &ToolEventBus::ToolStats::completed)
        .def_readonly("errors", &ToolEventBus::ToolStats::errors)
        .def_readonly("avg_latency_ms", &ToolEventBus::ToolStats::avg_latency_ms)
        .def("__repr__", [](const ToolEventBus::ToolStats& s) {
            return "<ToolStats " + s.tool_name
                   + " fired=" + std::to_string(s.fired)
                   + " ok=" + std::to_string(s.completed)
                   + " err=" + std::to_string(s.errors) + ">";
        });

    // ---- ToolEventBus ----
    py::class_<ToolEventBus>(m, "ToolEventBus")
        .def(py::init<size_t>(),
             py::arg("worker_threads") = 4)
        .def("subscribe", &ToolEventBus::subscribe,
             py::arg("tool_name"), py::arg("handler"))
        .def("fire", &ToolEventBus::fire,
             py::arg("tool_name"), py::arg("payload_json"))
        .def("fire_and_wait", &ToolEventBus::fire_and_wait,
             py::call_guard<py::gil_scoped_release>(),
             py::arg("tool_name"), py::arg("payload_json"),
             py::arg("timeout_ms") = 30000)
        .def("fire_batch", &ToolEventBus::fire_batch,
             py::call_guard<py::gil_scoped_release>(),
             py::arg("events"), py::arg("timeout_ms") = 30000)
        .def_property_readonly("pending_count", &ToolEventBus::pending_count)
        .def_property_readonly("total_fired", &ToolEventBus::total_fired)
        .def_property_readonly("total_completed", &ToolEventBus::total_completed)
        .def("get_stats", &ToolEventBus::get_stats);

    // ---- VoskEngine ----
    py::class_<VoskEngine>(m, "VoskEngine")
        .def(py::init<>())
        .def("load_model", &VoskEngine::load_model)
        .def("is_loaded", &VoskEngine::is_loaded)
        .def("listen_once", &VoskEngine::listen_once,
             py::arg("capturer"),
             py::arg("on_partial") = nullptr,
             py::arg("on_status") = nullptr,
             py::arg("sample_rate_hz") = 16000.0f,
             py::arg("max_silence_frames") = 50);

    // ---- ZeroCopyBuffer (C++ → Python numpy 零拷贝通道) ----
    py::class_<ZeroCopyBuffer>(m, "ZeroCopyBuffer")
        .def(py::init<size_t>(),
             py::arg("max_frames") = 4,
             "Create a zero-copy ring buffer. max_frames controls how many "
             "frames can be buffered before oldest is overwritten.")
        .def("produce", [](ZeroCopyBuffer& self,
                           py::array_t<int16_t, py::array::c_style> samples) {
            auto buf = samples.request();
            self.produce(std::vector<int16_t>(
                static_cast<const int16_t*>(buf.ptr),
                static_cast<const int16_t*>(buf.ptr) + buf.size));
        }, py::arg("samples"),
           "Write PCM samples to the buffer (from numpy or C++ code).")
        .def("consume_as_numpy", &ZeroCopyBuffer::consume_as_numpy,
             py::arg("timeout_ms") = 2000,
             "Block until data is available. Returns numpy int16 array whose "
             "underlying buffer points directly into C++ memory — ZERO COPY. "
             "The numpy array holds a reference-counted handle to the data, "
             "so the memory stays valid until Python GC collects the array. "
             "Returns None on timeout.")
        .def_property_readonly("produced_count", &ZeroCopyBuffer::produced_count)
        .def_property_readonly("consumed_count", &ZeroCopyBuffer::consumed_count)
        .def_property_readonly("queue_size", &ZeroCopyBuffer::queue_size);

    // ---- ZeroCopyCapture (CSI camera → DMA → CUDA UMA → Python numpy) ----
    py::class_<ZeroCopyCapture>(m, "ZeroCopyCapture")
        .def(py::init<size_t>(),
             py::arg("max_frames") = 4,
             "Create a zero-copy camera capture pipeline. "
             "Uses GStreamer DMA from CSI camera. "
             "Frames are captured into shared CPU/GPU memory (UMA). "
             "read() returns numpy arrays backed by this memory — zero copy.")
        .def("start", &ZeroCopyCapture::start,
             py::arg("device_id") = 0,
             py::arg("width") = 1280,
             py::arg("height") = 720,
             py::arg("fps") = 30,
             "Start the CSI camera capture pipeline.")
        .def("read", [](ZeroCopyCapture& self, int timeout_ms) -> py::object {
            auto frame = self.read_raw(timeout_ms);
            if (!frame.mat) return py::none();

            auto mat = frame.mat;
            int h = mat->height;
            int w = mat->width;
            int c = mat->channels;
            const uint8_t* ptr = mat->data.data();
            size_t actual = std::min(
                static_cast<size_t>(w) * h * c, mat->data.size());

            // Zero-copy: numpy buffer = GpuMat::data()
            // capsule holds shared_ptr<GpuMat> — Python GC → mat released
            auto* heap = new std::shared_ptr<GpuMat>(mat);
            auto* cap = PyCapsule_New(
                heap, "gpu_mat",
                [](PyObject* cp) {
                    delete static_cast<std::shared_ptr<GpuMat>*>(
                        PyCapsule_GetPointer(cp, "gpu_mat"));
                });
            py::capsule pycap(py::reinterpret_steal<py::capsule>(cap));

            auto arr = py::array_t<uint8_t>(
                {static_cast<ssize_t>(actual)}, ptr, pycap);

            return py::make_tuple(
                arr, frame.timestamp_ns, mat->width, mat->height, mat->channels);
        }, py::arg("timeout_ms") = 5000,
             "Block until a frame is available. "
             "Returns (numpy_array, timestamp_ns, width, height, channels) "
             "or None on timeout. "
             "The numpy array's buffer lives in CUDA Unified Memory — "
             "both CPU and GPU (MedGemma/TensorRT) can access it without copying.")
        .def("stop", &ZeroCopyCapture::stop)
        .def_property_readonly("is_running", &ZeroCopyCapture::is_running)
        .def_property_readonly("captured_count", &ZeroCopyCapture::captured_count)
        .def("set_status_callback", &ZeroCopyCapture::set_status_callback,
             py::arg("callback"),
             "Set a callback for status messages (e.g. camera started/stopped).");
}
