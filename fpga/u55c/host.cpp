// Native XRT host for one independent, little-endian capture.
#include <xrt/xrt_bo.h>
#include <xrt/xrt_device.h>
#include <xrt/xrt_hw_context.h>
#include <xrt/xrt_kernel.h>

#include <array>
#include <bitset>
#include <charconv>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>

static unsigned parse_device(const std::string& text) {
    unsigned device = 0;
    const auto end = text.data() + text.size();
    auto result = std::from_chars(text.data(), end, device);
    if (result.ec != std::errc{} || result.ptr != end)
        throw std::runtime_error("Expected a nonnegative XRT device index");
    return device;
}

static void wait_for_completion(xrt::run& run, const std::string& name) {
    auto status = run.wait(120000u);
    if (status != ERT_CMD_STATE_COMPLETED)
        throw std::runtime_error(name + " failed or timed out, XRT state " + std::to_string(status));
}

int main(int argc, char** argv) try {
    if (argc != 5)
        throw std::runtime_error("Usage: pfb_xrt DEVICE XCLBIN INPUT.job OUTPUT.records");
    const unsigned index = parse_device(argv[1]);
    std::ifstream input(argv[3], std::ios::binary | std::ios::ate);
    if (!input) throw std::runtime_error("Cannot open input job");
    const std::streamoff bytes = input.tellg();
    std::array<uint32_t, 4> mask{};
    constexpr std::streamoff header_bytes = sizeof(mask);
    constexpr size_t hop_bytes = 64 * sizeof(uint32_t);
    if (bytes <= header_bytes || (bytes - header_bytes) % hop_bytes != 0)
        throw std::runtime_error("Expected a 16-byte mask followed by complete 64-sample hops");
    input.seekg(0);
    input.read(reinterpret_cast<char*>(mask.data()), header_bytes);
    unsigned selected = 0;
    for (auto word : mask) selected += std::bitset<32>(word).count();
    if (!input || !selected) throw std::runtime_error("Select at least one bin");
    const uint64_t words = bytes / sizeof(uint32_t);
    const uint64_t records = (bytes - header_bytes) / hop_bytes * selected;
    if (words > UINT32_MAX || records > UINT32_MAX || records > SIZE_MAX / 16)
        throw std::runtime_error("Capture exceeds the kernel counter range");
    if (std::string(argv[3]) == argv[4] || std::string(argv[2]) == argv[4])
        throw std::runtime_error("Use a separate output file");

    const xrt::xclbin image{std::string(argv[2])};
    xrt::device device(index);
    xrt::hw_context context(device, device.register_xclbin(image));
    xrt::kernel reader(context, "pfb_read");
    xrt::kernel writer(context, "pfb_write");
    xrt::bo src(device, bytes, reader.group_id(0));
    xrt::bo dst(device, records * 16, writer.group_id(0));
    auto* data = src.map<char*>();
    std::memcpy(data, mask.data(), header_bytes);
    input.read(data + header_bytes, bytes - header_bytes);
    if (!input) throw std::runtime_error("Incomplete input capture");
    src.sync(XCL_BO_SYNC_BO_TO_DEVICE);

    xrt::run consume(writer), produce(reader);
    consume.set_arg(0, dst);
    consume.set_arg(1, static_cast<uint32_t>(records));
    produce.set_arg(0, src);
    produce.set_arg(1, static_cast<uint32_t>(words));
    consume.start();
    try {
        produce.start();
        wait_for_completion(produce, "pfb_read");
        wait_for_completion(consume, "pfb_write");
    } catch (...) {
        try { produce.abort(); } catch (...) {}
        try { consume.abort(); } catch (...) {}
        throw;
    }
    dst.sync(XCL_BO_SYNC_BO_FROM_DEVICE);
    std::ofstream output(argv[4], std::ios::binary);
    output.write(dst.map<char*>(), records * 16);
    output.close();
    if (!output) throw std::runtime_error("Failed to write output records");
    std::cout << records << " records from " << selected << " selected bins\n";
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
