#pragma once
#include <openssl/evp.h>
#include <array>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <vector>

namespace tg {
using Word = uint32_t;
using Words = std::vector<Word>;
using Order = std::vector<size_t>;
struct Share {
    Word a = 0, b = 0;
    Share operator+(Share y) const { return {a + y.a, b + y.b}; }
    Share operator-(Share y) const { return {a - y.a, b - y.b}; }
    Word product(Share y) const { return a*y.a + a*y.b + b*y.a; }
};
using Vec = std::vector<Share>;
struct Rows {
    size_t n, width;
    Vec data, scratch;
    Rows(size_t n, size_t width);
    Share* operator[](size_t i) { return data.data() + i*width; }
    const Share* operator[](size_t i) const { return data.data() + i*width; }
    void gather(const Order& order);
};

void send_all(int fd, const void* p, size_t n);
void receive_all(int fd, void* p, size_t n);
struct Links {
    int prev, next;
    uint64_t bytes = 0, rounds = 0;
    void exchange(int out, int in, const void* x, void* y, size_t size);
    void send(int fd, const Words& x);
};

using Seed = std::array<unsigned char, 32>;
Seed random_seed();
class Random {
    std::unique_ptr<EVP_CIPHER_CTX, decltype(&EVP_CIPHER_CTX_free)> ctx{nullptr, EVP_CIPHER_CTX_free};
    std::array<Word, 8192> block{};
    size_t pos = block.size();
    void refill();
public:
    void init(const Seed& key);
    Word next() {
        if (pos == block.size()) refill();
        return block[pos++];
    }
    Order permutation(size_t n);
};

class RSS {
    using Plan = std::array<Order, 3>;
    int id;
    Links& io;
    Random left, right;
    void mix(Rows& x, int first, const Order& order);
    void shuffle(Rows& x, const Plan& p, bool inverse);
    Order open_blinded(const Rows& x);
public:
    uint64_t products = 0, sort_products = 0, sorts = 0;
    RSS(int party, Links& net);
    Share constant(Word x) const { return {id == 0 ? x : 0, id == 2 ? x : 0}; }
    Vec reshare(Words local);
    Vec multiply(const Vec& x, const Vec& y);
    void apply(const Vec& permutation, Rows& x, bool gather);
    Vec stable_order(Rows keys);
};
}
