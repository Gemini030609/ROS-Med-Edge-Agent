#include "med_agent_cpp/asr/vosk_engine.h"

#include <array>
#include <cstdint>
#include <iostream>
#include <string>

int main(int argc, char** argv) {
    if (argc != 2) {
        std::cerr << "usage: asr_cpp_pcm_probe MODEL_PATH < pcm16le_16khz\n";
        return 2;
    }

    med_agent_cpp::VoskEngine engine;
    if (!engine.load_model(argv[1])) return 2;
    auto session = engine.new_session(16000.0f);
    if (!session || !session->recognizer) return 2;

    std::array<int16_t, 4000> frame{};
    std::string completed;
    while (std::cin.read(reinterpret_cast<char*>(frame.data()),
                         frame.size() * sizeof(int16_t)) || std::cin.gcount() > 0) {
        const auto count = static_cast<int>(std::cin.gcount() / sizeof(int16_t));
        if (engine.accept_waveform(*session, frame.data(), count)) {
            completed = engine.result(*session);
            break;
        }
    }
    std::cout << (completed.empty() ? engine.final_result(*session) : completed) << '\n';
    return 0;
}
