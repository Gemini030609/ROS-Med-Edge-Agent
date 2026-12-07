#include "med_agent_cpp/audio/noise_suppressor.h"

#include <cstdint>
#include <cstring>
#include <iostream>
#include <iterator>
#include <vector>

int main() {
    std::vector<char> input(std::istreambuf_iterator<char>{std::cin}, {});
    if (input.empty() || input.size() % (160 * sizeof(int16_t)) != 0) return 2;
    std::vector<int16_t> samples(input.size() / sizeof(int16_t));
    std::memcpy(samples.data(), input.data(), input.size());
    med_agent_cpp::NoiseSuppressor suppressor(16000, 1);
    if (!suppressor.is_ready() || !suppressor.process(samples)) return 3;
    std::cout.write(reinterpret_cast<const char*>(samples.data()), input.size());
    return std::cout.good() ? 0 : 4;
}
