#include "protocol.hpp"
#include <arpa/inet.h>
#include <netinet/tcp.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#include <algorithm>
#include <cerrno>
#include <charconv>
#include <csignal>
#include <cstdlib>
#include <fstream>
#include <functional>
#include <iomanip>
#include <iostream>
#include <limits>
#include <set>
#include <sstream>
#include <stdexcept>
#include <system_error>
#include <utility>

namespace tg {
namespace {
struct Query { uint64_t time, window; };
struct Options {
    Config cfg;
    std::string path;
    std::vector<Query> queries;
    uint64_t max_mib = 1024;
};
struct Edge { Word u, v; uint64_t time; };

uint64_t number(const std::string& s) {
    uint64_t x = 0;
    auto r = std::from_chars(s.data(), s.data()+s.size(), x);
    if (r.ec != std::errc{} || r.ptr != s.data()+s.size())
        throw std::invalid_argument("expected a nonnegative integer: " + s);
    return x;
}

Options parse(int argc, char** argv) {
    Options o;
    if (auto limit = std::getenv("TRIGUARD_MAX_TUPLE_MIB")) o.max_mib = number(limit);
    for (int i = 1; i < argc; ++i) {
        std::string key = argv[i];
        if (key == "--help") {
            std::cout << "triguard --input STREAM --vertices K --query T:W [--query T:W ...]\n"
                         "         [--variant full|recompute|reuse] [--scan parallel|sequential]\n"
                         "         [--max-tuple-mib MIB]\n";
            std::exit(0);
        }
        if (i+1 == argc) throw std::invalid_argument("value missing for " + key);
        std::string v = argv[++i];
        if (key == "--input") o.path = v;
        else if (key == "--vertices") o.cfg.K = number(v);
        else if (key == "--max-tuple-mib") o.max_mib = number(v);
        else if (key == "--query") {
            auto p = v.find(':');
            if (p == std::string::npos) throw std::invalid_argument("query format is T:W");
            Query q{number(v.substr(0,p)), number(v.substr(p+1))};
            if (!q.window) throw std::invalid_argument("W must be positive");
            o.queries.push_back(q);
        } else if (key == "--variant" && (v == "reuse" || v == "recompute" || v == "full"))
            o.cfg.variant = v;
        else if (key == "--scan" && (v == "parallel" || v == "sequential")) o.cfg.scan = v;
        else throw std::invalid_argument("invalid option: " + key + " " + v);
    }
    if (o.path.empty() || o.queries.empty() || o.cfg.K < 2 || o.cfg.K > (1ULL<<32) || !o.max_mib)
        throw std::invalid_argument("supply --input, --vertices (2..2^32), --query T:W and a positive memory limit");
    return o;
}

std::vector<Edge> read_stream(const Options& o) {
    std::ifstream in(o.path);
    if (!in) throw std::runtime_error("cannot open input file");
    std::vector<Edge> edges;
    std::string line;
    size_t idx = 0;
    while (std::getline(in, line)) {
        ++idx;
        std::istringstream s(line);
        std::string a,b,c,extra;
        if (!(s>>a) || a[0] == '#') continue;
        if (!(s>>b>>c) || s>>extra) throw std::invalid_argument("expected src dst timestamp at line " + std::to_string(idx));
        auto u=number(a), v=number(b), t=number(c);
        if (u >= o.cfg.K || v >= o.cfg.K || u == v || (!edges.empty() && edges.back().time > t))
            throw std::invalid_argument("invalid vertex, self-loop or unsorted time at line " + std::to_string(idx));
        edges.push_back({Word(u),Word(v),t});
    }
    if (in.bad()) throw std::runtime_error("input read failed");
    return edges;
}

template<class T, class Compare = std::less<>>
std::pair<size_t, size_t> active_range(const std::vector<T>& records, Query q, Compare before = {}) {
    auto after = [&](uint64_t t) {
        auto it = std::upper_bound(records.begin(), records.end(), t, before);
        return static_cast<size_t>(it - records.begin());
    };
    // A negative lower bound includes all arrivals at timestamp zero.
    return {q.time < q.window ? 0 : after(q.time - q.window), after(q.time)};
}

void validate(const Options& o, const std::vector<Edge>& stream) {
    for (auto q : o.queries) {
        auto [first, last] = active_range(stream, q, [](uint64_t t, const Edge& x){ return t < x.time; });
        std::set<uint64_t> seen;
        for (size_t i = first; i < last; ++i) {
            const auto& x = stream[i];
            if (!seen.insert((uint64_t(x.u)<<32)|x.v).second)
                throw std::invalid_argument("duplicate active ordered pair; normalize with scripts/prepare.py");
        }
        uint64_t e = last - first;
        if (e && e > std::numeric_limits<uint64_t>::max()/e/e)
            throw std::length_error("E^3 must be below 2^64 for the 32-bit ring");
        uint64_t b = o.cfg.variant == "full" ? o.cfg.K : std::min<uint64_t>(o.cfg.K, e);
        auto bytes = 2*3*e*(2*bits_for(o.cfg.K)+1+6*b)*sizeof(Share);
        if ((bytes+1048575)/1048576 > o.max_mib)
            throw std::length_error("DAG-list buffers require " + std::to_string((bytes+1048575)/1048576) +
                " MiB per party; check available RAM before raising --max-tuple-mib");
    }
}

void check(int rc) {
    if (rc < 0) throw std::system_error(errno, std::generic_category(), "loopback channel");
}

struct Pair { int a, b; };
Pair tcp_pair() {
    int listener = socket(AF_INET, SOCK_STREAM, 0);
    check(listener);
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    socklen_t len = sizeof(addr);
    check(bind(listener, reinterpret_cast<sockaddr*>(&addr), len));
    check(getsockname(listener, reinterpret_cast<sockaddr*>(&addr), &len));
    check(listen(listener, 1));
    int a = socket(AF_INET, SOCK_STREAM, 0);
    check(a);
    check(connect(a, reinterpret_cast<sockaddr*>(&addr), len));
    int b = accept(listener, nullptr, nullptr);
    check(b);
    close(listener);
    int one = 1;
    for (int fd : {a,b}) check(setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one)));
    return {a,b};
}

void worker(int id, int owner, Links net, const Options& o) {
    RSS rss(id, net);
    const auto width = 2*bits_for(o.cfg.K);
    std::vector<uint64_t> times;
    Vec shares;
    for (auto q : o.queries) {
        uint64_t count;
        receive_all(owner, &count, sizeof(count));
        size_t before = times.size();
        times.resize(before+count);
        shares.resize(times.size()*width);
        if (count) {
            receive_all(owner, times.data()+before, count*sizeof(uint64_t));
            receive_all(owner, shares.data()+before*width, count*width*sizeof(Share));
        }
        auto [first, last] = active_range(times, q);
        Rows input(last - first, width);
        if (input.n)
            std::copy_n(shares.data() + first*width, input.data.size(), input.data.begin());
        Word ready = 1, other;
        for (int i = 0; i < 2; ++i)
            net.exchange(net.prev, net.next, &ready, &other, sizeof(Word));
        auto report = query(rss, net, o.cfg, input);
        if (!input.n && o.cfg.variant == "full") report.B = o.cfg.K;
        send_all(owner, &report, sizeof(report));
    }
}

uint64_t upload(const std::array<int,3>& ports, const std::vector<Edge>& edges,
                size_t begin, size_t end, size_t ell, Random& rng) {
    uint64_t count = end-begin;
    std::vector<uint64_t> times(count);
    std::array<Vec,3> buffers;
    for (auto& x : buffers) x.resize(count*2*ell);
    for (size_t i = 0; i < count; ++i) {
        auto x = edges[begin+i];
        times[i] = x.time;
        for (size_t k = 0; k < 2*ell; ++k) {
            Word bit = ((k < ell ? x.u : x.v) >> (k%ell)) & 1;
            Word a = rng.next(), b = rng.next(), c = bit-a-b;
            size_t j = i*2*ell+k;
            buffers[0][j] = {a,b};
            buffers[1][j] = {b,c};
            buffers[2][j] = {c,a};
        }
    }
    for (int i = 0; i < 3; ++i) {
        send_all(ports[i], &count, sizeof(count));
        send_all(ports[i], times.data(), times.size()*sizeof(uint64_t));
        send_all(ports[i], buffers[i].data(), buffers[i].size()*sizeof(Share));
    }
    return 3*count*(sizeof(uint64_t)+2*ell*sizeof(Share));
}

void print_result(const Config& cfg, Query q, const std::array<Report,3>& reports,
                  size_t added, uint64_t upload_bytes) {
    Word c = 0, f = 0;
    uint64_t total = 0, rounds = 0;
    double time = -1;
    size_t slowest = 0;
    for (size_t i = 0; i < 3; ++i) {
        c += reports[i].cycle_sum;
        f += reports[i].flow_sum;
        double elapsed = 0;
        for (auto s : reports[i].stages) { elapsed += s.seconds; total += s.bytes; }
        if (elapsed > time) { slowest = i; time = elapsed; }
    }
    if (c%3) throw std::runtime_error("cycle sum is not divisible by three");
    auto& r = reports[slowest];
    for (auto s : r.stages) rounds += s.rounds;
    std::cout << std::setprecision(14) << "{\"method\":\"triguard\",\"K\":" << cfg.K
              << ",\"t\":" << q.time << ",\"W\":" << q.window << ",\"E\":" << r.E
              << ",\"B\":" << r.B << ",\"variant\":\"" << cfg.variant << "\",\"scan\":\""
              << cfg.scan << "\",\"cycle\":" << c/3 << ",\"flow\":" << f
              << ",\"uploaded_edges\":" << added << ",\"upload_bytes\":" << upload_bytes
              << ",\"runtime_s\":" << time << ",\"server_bytes\":" << total
              << ",\"rounds\":" << rounds << ",\"tuple_bytes\":" << r.tuple_bytes
              << ",\"stages\":{";
    const char* names[] = {"secPrep","secAgg","secCopy","secCount"};
    for (size_t i = 0; i < 4; ++i) {
        auto s = r.stages[i];
        uint64_t bytes = 0;
        for (auto& p : reports) bytes += p.stages[i].bytes;
        if (i) std::cout << ',';
        std::cout << '"' << names[i] << "\":{\"runtime_s\":" << s.seconds
                  << ",\"server_bytes\":" << bytes << ",\"rounds\":" << s.rounds
                  << ",\"reshares\":" << s.reshares << ",\"sorts\":" << s.sorts << '}';
    }
    std::cout << "}}" << std::endl;
}

void owner(const Options& o, const std::array<int,3>& ports) {
    auto edges = read_stream(o);
    validate(o, edges);
    Random rng;
    rng.init(random_seed());
    size_t end = 0;
    for (auto q : o.queries) {
        size_t begin = end;
        while (end < edges.size() && edges[end].time <= q.time) ++end;
        auto bytes = upload(ports, edges, begin, end, bits_for(o.cfg.K), rng);
        std::array<Report,3> reports;
        for (int i = 0; i < 3; ++i) receive_all(ports[i], &reports[i], sizeof(Report));
        print_result(o.cfg, q, reports, end-begin, bytes);
    }
}

// Open the owner's input only after forking and closing unrelated connections.
void run(const Options& o) {
    std::array<Pair,3> up, ring;
    std::array<int,3> ports;
    std::vector<int> fds;
    for (int i = 0; i < 3; ++i) {
        up[i] = tcp_pair();
        ring[i] = tcp_pair();
        ports[i] = up[i].a;
        for (int fd : {up[i].a,up[i].b,ring[i].a,ring[i].b}) fds.push_back(fd);
    }
    std::vector<pid_t> children;
    try {
        for (int i = 0; i < 3; ++i) {
            pid_t pid = fork();
            check(pid);
            if (!pid) {
                Links net{ring[(i+2)%3].b, ring[i].a};
                for (int fd : fds)
                    if (fd != up[i].b && fd != net.prev && fd != net.next) close(fd);
                try { worker(i, up[i].b, net, o); }
                catch (const std::exception& e) {
                    std::cerr << "server " << i << ": " << e.what() << '\n';
                    _exit(1);
                }
                _exit(0);
            }
            children.push_back(pid);
        }
        for (int i = 0; i < 3; ++i) { close(up[i].b); close(ring[i].a); close(ring[i].b); }
        owner(o, ports);
        for (int fd : ports) close(fd);
        while (!children.empty()) {
            int status;
            auto pid = children.back();
            while (waitpid(pid, &status, 0) < 0) if (errno != EINTR) check(-1);
            children.pop_back();
            if (!WIFEXITED(status) || WEXITSTATUS(status)) throw std::runtime_error("server failed");
        }
    } catch (...) {
        for (pid_t pid : children) kill(pid, SIGTERM);
        for (pid_t pid : children) while (waitpid(pid, nullptr, 0) < 0 && errno == EINTR) {}
        throw;
    }
}
}
}

int main(int argc, char** argv) {
    std::signal(SIGPIPE, SIG_IGN);
    try { tg::run(tg::parse(argc,argv)); }
    catch (const std::exception& e) {
        std::cerr << "triguard: " << e.what() << '\n';
        return 1;
    }
}
