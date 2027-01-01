#include "rss.hpp"
#include <sys/socket.h>
#include <poll.h>
#include <openssl/rand.h>
#include <algorithm>
#include <cerrno>
#include <numeric>
#include <stdexcept>
#include <system_error>

namespace tg {
namespace {
void check_io(ssize_t n) {
    if (n == 0) throw std::runtime_error("peer closed its connection");
    if (n < 0 && errno != EINTR && errno != EAGAIN && errno != EWOULDBLOCK)
        throw std::system_error(errno, std::generic_category(), "socket");
}

Order invert(const Order& p) {
    Order out(p.size());
    for (size_t i = 0; i < p.size(); ++i) out[p[i]] = i;
    return out;
}
}

void send_all(int fd, const void* p, size_t n) {
    auto src = static_cast<const char*>(p);
    while (n) {
        ssize_t k = ::send(fd, src, n, 0);
        check_io(k);
        if (k > 0) { src += k; n -= k; }
    }
}

void receive_all(int fd, void* p, size_t n) {
    auto dst = static_cast<char*>(p);
    while (n) {
        ssize_t k = ::recv(fd, dst, n, 0);
        check_io(k);
        if (k > 0) { dst += k; n -= k; }
    }
}

void Links::exchange(int out, int in, const void* x, void* y, size_t size) {
    const auto src = static_cast<const char*>(x);
    auto dst = static_cast<char*>(y);
    size_t sent = 0, got = 0;
    while (sent < size || got < size) {
        pollfd fds[2] = {{sent < size ? out : -1, POLLOUT, 0}, {got < size ? in : -1, POLLIN, 0}};
        int rc = poll(fds, 2, -1);
        if (rc < 0 && errno == EINTR) continue;
        if (rc < 0) throw std::system_error(errno, std::generic_category(), "poll");
        if (fds[0].revents) {
            auto k = ::send(out, src + sent, size - sent, MSG_DONTWAIT);
            check_io(k);
            if (k > 0) sent += k;
        }
        if (fds[1].revents) {
            auto k = ::recv(in, dst + got, size - got, MSG_DONTWAIT);
            check_io(k);
            if (k > 0) got += k;
        }
    }
    bytes += sent;
    ++rounds;
}

void Links::send(int fd, const Words& x) {
    send_all(fd, x.data(), x.size()*sizeof(Word));
    bytes += x.size()*sizeof(Word);
}

Seed random_seed() {
    Seed key;
    if (RAND_bytes(key.data(), key.size()) != 1) throw std::runtime_error("RAND_bytes failed");
    return key;
}

void Random::init(const Seed& key) {
    ctx.reset(EVP_CIPHER_CTX_new());
    std::array<unsigned char, 16> iv{};
    if (!ctx || EVP_EncryptInit_ex(ctx.get(), EVP_chacha20(), nullptr, key.data(), iv.data()) != 1)
        throw std::runtime_error("ChaCha20 initialization failed");
    pos = block.size();
}

void Random::refill() {
    static const unsigned char zeros[sizeof(block)] = {};
    int count = 0;
    if (EVP_EncryptUpdate(ctx.get(), reinterpret_cast<unsigned char*>(block.data()), &count,
                          zeros, sizeof(block)) != 1 || count != int(sizeof(block)))
        throw std::runtime_error("mask generation failed");
    pos = 0;
}

Order Random::permutation(size_t n) {
    Order o(n);
    std::iota(o.begin(), o.end(), 0);
    for (Word k = Word(n); k > 1; --k) {
        Word r;
        do { r = next(); } while (r < Word(0 - k) % k);
        std::swap(o[k-1], o[r % k]);
    }
    return o;
}

Rows::Rows(size_t n, size_t width) : n(n), width(width) {
    if (n && width > data.max_size()/n) throw std::length_error("tuple matrix too large");
    data.resize(n*width);
}

void Rows::gather(const Order& order) {
    scratch.resize(data.size());
    for (size_t i = 0; i < n; ++i)
        std::copy_n((*this)[order[i]], width, scratch.data()+i*width);
    data.swap(scratch);
}

RSS::RSS(int party, Links& net) : id(party), io(net) {
    Seed mine = random_seed(), theirs;
    io.exchange(io.prev, io.next, mine.data(), theirs.data(), mine.size());
    left.init(mine);
    right.init(theirs);
}

Vec RSS::reshare(Words local) {
    products += local.size();
    for (auto& x : local) x += left.next() - right.next();
    Words other(local.size());
    io.exchange(io.prev, io.next, local.data(), other.data(), local.size()*sizeof(Word));
    Vec out(local.size());
    for (size_t i = 0; i < out.size(); ++i) out[i] = {local[i], other[i]};
    return out;
}

Vec RSS::multiply(const Vec& x, const Vec& y) {
    Words z(x.size());
    for (size_t i = 0; i < z.size(); ++i) z[i] = x[i].product(y[i]);
    return reshare(std::move(z));
}

// Parties A and B share a permutation and two masks. C receives only refreshed components.
void RSS::mix(Rows& x, int first, const Order& order) {
    int role = (id - first + 3) % 3;
    if (role != 2) x.gather(order);
    constexpr size_t chunk = 32768;
    Words buf;
    for (size_t off = 0; off < x.data.size(); off += chunk) {
        buf.resize(std::min(chunk, x.data.size()-off));
        if (role == 2) {
            receive_all(io.next, buf.data(), buf.size()*sizeof(Word));
            for (size_t j = 0; j < buf.size(); ++j) x.data[off+j].b = buf[j];
            receive_all(io.prev, buf.data(), buf.size()*sizeof(Word));
            for (size_t j = 0; j < buf.size(); ++j) x.data[off+j].a = buf[j];
        } else {
            Random& common = role == 0 ? right : left;
            for (size_t j = 0; j < buf.size(); ++j) {
                auto& s = x.data[off+j];
                Word r = common.next(), t = common.next();
                if (role == 0) {
                    s.b -= r+t;
                    buf[j] = (s.a += r);
                } else {
                    s.a -= r+t;
                    buf[j] = (s.b += t);
                }
            }
            io.send(role == 0 ? io.prev : io.next, buf);
        }
    }
    ++io.rounds;
}

void RSS::shuffle(Rows& x, const Plan& plan, bool inverse) {
    for (int i = 0; i < 3; ++i) {
        int first = inverse ? 2-i : i;
        if (inverse) mix(x, first, invert(plan[first]));
        else mix(x, first, plan[first]);
    }
}

Order RSS::open_blinded(const Rows& x) {
    Words sent(x.n), missing(x.n);
    for (size_t i = 0; i < x.n; ++i) sent[i] = x[i][0].a;
    io.exchange(io.next, io.prev, sent.data(), missing.data(), x.n*sizeof(Word));
    Order o(x.n);
    std::vector<bool> seen(x.n);
    for (size_t i = 0; i < x.n; ++i) {
        Word k = sent[i] + x[i][0].b + missing[i];
        if (k >= x.n || seen[k]) throw std::runtime_error("invalid blinded permutation");
        seen[k] = true;
        o[i] = k;
    }
    return o;
}

// Only a freshly shuffled permutation is opened. Reuse never repeats its blinding.
void RSS::apply(const Vec& permutation, Rows& x, bool gather) {
    Plan plan;
    plan[id] = right.permutation(x.n);
    plan[(id+2)%3] = left.permutation(x.n);
    Rows key(x.n, 1);
    key.data = permutation;
    shuffle(key, plan, false);
    auto p = open_blinded(key);
    if (gather) {
        x.gather(p);
        shuffle(x, plan, true);
    } else {
        shuffle(x, plan, false);
        x.gather(invert(p));
    }
}

// LSD radix sort. Each pass computes secret stable destinations with prefix sums.
Vec RSS::stable_order(Rows keys) {
    ++sorts;
    const size_t n = keys.n, bits = keys.width;
    Rows a(n, bits+1);
    for (size_t i = 0; i < n; ++i) {
        std::copy_n(keys[i], bits, a[i]);
        a[i][bits] = constant(Word(i));
    }
    for (size_t bit = 0; bit < bits; ++bit) {
        Share ones{};
        for (size_t i = 0; i < n; ++i) ones = ones + a[i][bit];
        Share zeros = constant(Word(n)) - ones, prefix{};
        Vec base(n), flag(n), delta(n);
        for (size_t i = 0; i < n; ++i) {
            flag[i] = a[i][bit];
            prefix = prefix + flag[i];
            base[i] = constant(Word(i)) - prefix;
            delta[i] = zeros + prefix - constant(1) - base[i];
        }
        auto dest = multiply(flag, delta);
        sort_products += n;
        for (size_t i = 0; i < n; ++i) dest[i] = dest[i] + base[i];
        apply(dest, a, false);
    }
    Vec result(n);
    for (size_t i = 0; i < n; ++i) result[i] = a[i][bits];
    return result;
}
}
