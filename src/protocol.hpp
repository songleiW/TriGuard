#pragma once
#include "rss.hpp"
#include <string>

namespace tg {
struct Config {
    size_t K = 0;
    std::string variant = "reuse", scan = "parallel";
};
struct Stage {
    double seconds = 0;
    uint64_t bytes = 0, rounds = 0, reshares = 0, sorts = 0;
};
struct Report {
    std::array<Stage, 4> stages{};
    uint64_t E = 0, B = 0, tuple_bytes = 0;
    Word cycle_sum = 0, flow_sum = 0;
};
size_t bits_for(size_t domain);
Report query(RSS& rss, Links& links, const Config& config, const Rows& edges);
}
