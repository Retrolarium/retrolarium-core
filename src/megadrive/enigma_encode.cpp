#include <retrolarium/core/megadrive/enigma.hpp>

#include <algorithm>
#include <cstdint>
#include <map>

namespace retrolarium::core {
namespace {

std::vector<int> wordsFromBytes(const std::vector<std::uint8_t>& data) {
    if (data.size() % 2 != 0) {
        throw EnigmaError("Enigma input tilemap must contain whole big-endian words");
    }
    std::vector<int> words;
    words.reserve(data.size() / 2);
    for (std::size_t index = 0; index < data.size(); index += 2) {
        words.push_back((data[index] << 8) | data[index + 1]);
    }
    return words;
}

int runLength(const std::vector<int>& values, std::size_t position, int step) {
    int length = 1;
    while (length < 16 && position + static_cast<std::size_t>(length) < values.size() &&
           values[position + static_cast<std::size_t>(length)] == ((values[position] + step * length) & 0xFFFF)) {
        ++length;
    }
    return length;
}

// A command consumes 1..16 words. Keep costs for just the next 16 positions
// plus the row being filled, and one byte per decision for reconstruction.
// An incrementing tile absent from the whole input cannot match again, so
// all such values share one additional column with no increment commands.
class Solver final {
public:
    Solver(const std::vector<int>& values, const std::vector<int>& distinct, int bitsCount, int staticTile)
        : stride_(distinct.size() + 1), columns_(65536, distinct.size()) {
        constexpr std::size_t kMaxStates = 1u << 24;
        if (values.size() * distinct.size() > kMaxStates) {
            throw EnigmaError("Enigma search exceeds 16777216 states (word count times distinct words)");
        }
        decisions_.resize(values.size() * stride_);
        costs_.resize(17 * stride_, 7);  // the terminal row costs seven bits
        for (std::size_t column = 0; column < distinct.size(); ++column) {
            columns_[distinct[column]] = column;
        }
        for (std::size_t end = values.size(); end > 0; --end) {
            const std::size_t position = end - 1;
            auto* costs = row(position);
            auto* commands = decisions_.data() + position * stride_;
            // For equal costs the oracle prefers the first mode, then
            // the shortest count within that mode. Try modes 4..7 in order.
            for (std::size_t column = 0; column < stride_; ++column) {
                costs[column] = 7 + bitsCount + row(end)[column];
                commands[column] = 0x40;
            }
            const auto consider = [&](int mode, int count, int bits) {
                const auto* tail = row(position + count);
                for (std::size_t column = 0; column < stride_; ++column) {
                    const int cost = bits + tail[column];
                    if (cost < costs[column]) {
                        costs[column] = cost;
                        commands[column] = static_cast<std::uint8_t>((mode << 4) | (count - 1));
                    }
                }
            };
            const int ascending = runLength(values, position, 1);
            const int lengths[] = {runLength(values, position, 0), ascending, runLength(values, position, -1)};
            if (values[position] == staticTile) {
                for (int count = 1; count <= lengths[0]; ++count) {
                    consider(1, count, 6);
                }
            }
            for (int mode = 4; mode <= 6; ++mode) {
                for (int count = 2; count <= lengths[mode - 4]; ++count) {
                    consider(mode, count, 7 + bitsCount);
                }
            }
            for (int count = 2; count <= 15 && position + count <= values.size(); ++count) {
                consider(7, count, 7 + count * bitsCount);
            }
            // Only a matching column can use mode 0. It wins ties ahead
            // of every other mode, with the shortest matching count first.
            const int tile = values[position];
            const std::size_t column = columns_[tile];
            for (int count = ascending; count >= 1; --count) {
                const int cost = 6 + row(position + count)[columns_[(tile + count) & 0xFFFF]];
                if (cost <= costs[column]) {
                    costs[column] = cost;
                    commands[column] = static_cast<std::uint8_t>(count - 1);
                }
            }
        }
    }

    std::size_t bestStart() const {
        return static_cast<std::size_t>(std::min_element(costs_.begin(), costs_.begin() + stride_ - 1) -
                                        costs_.begin());
    }

    int command(std::size_t position, int tile) const { return decisions_[position * stride_ + columns_[tile]]; }

private:
    int* row(std::size_t position) { return costs_.data() + (position % 17) * stride_; }
    std::size_t stride_;
    std::vector<std::size_t> columns_;
    std::vector<std::uint8_t> decisions_;
    std::vector<int> costs_;
};

class BitWriter final {
public:
    void write(int value, int count) {
        for (int shift = count - 1; shift >= 0; --shift) {
            bits_.push_back((value >> shift) & 1);
        }
    }

    [[nodiscard]] std::vector<std::uint8_t> toBytes() const {
        std::vector<std::uint8_t> out;
        for (std::size_t index = 0; index < bits_.size(); index += 8) {
            int value = 0;
            for (std::size_t offset = 0; offset < 8; ++offset) {
                value = (value << 1) | (index + offset < bits_.size() ? bits_[index + offset] : 0);
            }
            out.push_back(static_cast<std::uint8_t>(value));
        }
        return out;
    }

private:
    std::vector<int> bits_;
};

}  // namespace

static std::vector<std::uint8_t> encode(const std::vector<std::uint8_t>& data, bool compact) {
    if (data.size() > 0x10000) {
        throw EnigmaError("Enigma input tilemap exceeds the 64 KB decoder limit");
    }
    const std::vector<int> values = wordsFromBytes(data);
    if (values.empty()) {
        throw EnigmaError("Enigma cannot encode an empty tilemap");
    }

    // Matches max(1, largest.bit_length()) in the oracle.
    const int largest = *std::max_element(values.begin(), values.end());
    int bitsCount = 1;
    for (int probe = largest; probe > 1; probe >>= 1) {
        ++bitsCount;
    }
    if (bitsCount > 16) {
        throw EnigmaError("Enigma tile words must fit in sixteen bits");
    }

    // The most frequent word wins; a tie goes to the smaller value, which is
    // what the oracle's max() over (frequency, -value) selects.
    std::map<int, int> frequencies;
    for (const int value : values) {
        ++frequencies[value];
    }
    int staticTile = frequencies.begin()->first;
    int bestFrequency = -1;
    for (const auto& entry : frequencies) {
        if (entry.second > bestFrequency) {
            bestFrequency = entry.second;
            staticTile = entry.first;
        }
    }

    std::vector<int> distinct(values);
    std::sort(distinct.begin(), distinct.end());
    distinct.erase(std::unique(distinct.begin(), distinct.end()), distinct.end());

    const Solver solver(values, distinct, bitsCount, compact ? staticTile : -1);
    const int bestIncTile = distinct[solver.bestStart()];
    BitWriter writer;
    int incTile = bestIncTile;
    for (std::size_t position = 0; position < values.size();) {
        const int command = solver.command(position, incTile);
        const int mode = command >> 4;
        const int count = (command & 15) + 1;
        writer.write(command, mode <= 1 ? 6 : 7);
        if (mode == 0) {
            incTile = (incTile + count) & 0xFFFF;
        } else if (mode != 1) {
            const int operands = mode == 7 ? count : 1;
            for (int index = 0; index < operands; ++index) {
                writer.write(values[position + index], bitsCount);
            }
        }
        position += count;
    }
    writer.write(0x7F, 7);

    std::vector<std::uint8_t> out{
        static_cast<std::uint8_t>(bitsCount & 0xFF),          0,
        static_cast<std::uint8_t>((bestIncTile >> 8) & 0xFF), static_cast<std::uint8_t>(bestIncTile & 0xFF),
        static_cast<std::uint8_t>((staticTile >> 8) & 0xFF),  static_cast<std::uint8_t>(staticTile & 0xFF),
    };
    const auto payload = writer.toBytes();
    out.insert(out.end(), payload.begin(), payload.end());
    return out;
}

std::vector<std::uint8_t> enigmaCompress(const std::vector<std::uint8_t>& data) { return encode(data, false); }

std::vector<std::uint8_t> enigmaCompressCompact(const std::vector<std::uint8_t>& data) { return encode(data, true); }

}  // namespace retrolarium::core
