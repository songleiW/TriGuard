#include "protocol.hpp"
#include <algorithm>
#include <chrono>
#include <utility>

namespace tg {
size_t bits_for(size_t domain) {
    size_t k = 0;
    for (size_t x = domain-1; x; x >>= 1) ++k;
    return k;
}

namespace {
using Clock = std::chrono::steady_clock;
enum class Key { Source, Destination, Vertex };
class Snapshot {
    RSS& rss;
    const Config& cfg;
    const size_t e, n, ell;
    const bool compact;
    const size_t B, flag, md, ms, sp, sn, dp, dn;
    Rows rows;
    Vec source_order;

    Vec order(Key key) {
        Rows bits(n, ell+1);
        for (size_t i = 0; i < n; ++i) {
            auto id = rows[i] + (key == Key::Destination ? ell : 0);
            if (key == Key::Vertex) {
                std::copy_n(id, ell, bits[i]);
                bits[i][ell] = rss.constant(1) - rows[i][flag];
            } else {
                bits[i][0] = rows[i][flag];
                std::copy_n(id, ell, bits[i]+1);
            }
        }
        return rss.stable_order(std::move(bits));
    }

    void reorder(Key key) {
        if (key == Key::Source && !source_order.empty()) {
            rss.apply(source_order, rows, true);
            source_order.clear();
        } else {
            rss.apply(order(key), rows, true);
        }
    }

    // A row stores (a,b) for q -> a*q+b. Each layer composes disjoint pairs.
    void prefix_layer(Rows& affine, size_t start, size_t stride) {
        if (start >= n) return;
        const size_t w = affine.width, count = 1 + (n-1-start)/(2*stride);
        Words local(count*w);
        for (size_t i = 0, j = start; i < count; ++i, j += 2*stride)
            for (size_t k = 0; k < w; ++k)
                local[i*w+k] = affine[j][0].product(affine[j-stride][k]);
        auto p = rss.reshare(std::move(local));
        for (size_t i = 0, j = start; i < count; ++i, j += 2*stride) {
            affine[j][0] = p[i*w];
            for (size_t k = 1; k < w; ++k)
                affine[j][k] = affine[j][k] + p[i*w+k];
        }
    }

    Rows labels() {
        const size_t h = bits_for(e+1);
        source_order = order(Key::Source);
        Rows meta(n, h+2);
        for (size_t i = 0; i < e; ++i) {
            meta[e+i][0] = rss.constant(1);
            meta[2*e+i][1] = rss.constant(1);
            for (size_t k = 0; k < h; ++k) meta[i][k+2] = rss.constant(((i+1)>>k)&1);
        }
        rss.apply(source_order, meta, true);
        Words local(n*(h+1));
        for (size_t j = 1; j < n; ++j) {
            local[j*(h+1)] = meta[j][0].product(meta[j-1][0]);
            for (size_t k = 0; k < h; ++k)
                local[j*(h+1)+1+k] = meta[j][0].product(meta[j-1][2+k]);
        }
        Rows affine(n, h+1);
        affine.data = rss.reshare(std::move(local));
        for (size_t j = 0; j < n; ++j) affine[j][0] = affine[j][0] + meta[j][1];
        if (cfg.scan == "parallel") {
            size_t s = 1;
            for (; s < n; s *= 2) prefix_layer(affine, 2*s-1, s);
            for (s /= 2; s; s /= 2) prefix_layer(affine, 3*s-1, s);
        } else {
            const Vec initial(h);
            for (size_t j = 0; j < n; ++j) {
                const Share* previous = j ? affine[j-1]+1 : initial.data();
                Words v(h);
                for (size_t k = 0; k < h; ++k)
                    v[k] = affine[j][0].product(previous[k]);
                auto p = rss.reshare(std::move(v));
                for (size_t k = 0; k < h; ++k) affine[j][1+k] = affine[j][1+k] + p[k];
            }
        }
        Rows q(n, h);
        for (size_t j = 0; j < n; ++j) std::copy_n(affine[j]+1, h, q[j]);
        rss.apply(source_order, q, false);
        if (cfg.variant == "recompute") source_order.clear();
        Rows bits(2*e, h);
        std::copy(q.data.begin()+e*h, q.data.end(), bits.data.begin());
        return bits;
    }

    // Process endpoints in public blocks to bound scratch space at large E.
    void expand(const Rows& bits) {
        const size_t h = bits.width, leaves = size_t(1)<<h;
        const size_t batch = std::max<size_t>(1, (1u<<22)/leaves);
        for (size_t start = 0; start < 2*e; start += batch) {
            size_t cnt = std::min(2*e-start, batch);
            Rows tree(cnt, leaves);
            for (size_t i = 0; i < cnt; ++i) {
                tree[i][1] = bits[start+i][h-1];
                tree[i][0] = rss.constant(1) - tree[i][1];
            }
            for (size_t level = 1; level < h; ++level) {
                size_t width = size_t(1)<<level;
                Words local(cnt*width);
                for (size_t i = 0; i < cnt; ++i)
                    for (size_t j = 0; j < width; ++j)
                        local[i*width+j] = tree[i][j].product(bits[start+i][h-1-level]);
                auto child = rss.reshare(std::move(local));
                for (size_t i = 0; i < cnt; ++i) {
                    for (size_t j = width; j-- > 0;) {
                        auto right = child[i*width+j];
                        tree[i][2*j] = tree[i][j] - right;
                        tree[i][2*j+1] = right;
                    }
                }
            }
            for (size_t i = 0; i < cnt; ++i) {
                size_t j = start+i;
                std::copy_n(tree[i]+(compact ? 1 : 0), B, rows[j%e]+(j < e ? md : ms));
            }
        }
    }

    void aggregate(Key key, size_t src, size_t dst) {
        for (size_t i = 0; i < n; ++i) std::copy_n(rows[i]+src, B, rows[i]+dst);
        reorder(key);
        for (size_t i = 1; i < n; ++i)
            for (size_t k = dst; k < dst+B; ++k)
                rows[i][k] = rows[i][k] + rows[i-1][k];
        reorder(Key::Vertex);
        for (size_t i = 2*e-1; i > 0; --i)
            for (size_t k = dst; k < dst+B; ++k)
                rows[i][k] = rows[i][k] - rows[i-1][k];
        for (size_t i = 2*e; i < n; ++i) std::fill_n(rows[i]+dst, B, Share{});
    }

    void propagate(Key key, size_t offset) {
        reorder(key);
        for (size_t i = n-1; i-- > 0;) {
            auto gate = rss.constant(1) - rows[i][flag];
            Words local(2*B);
            for (size_t k = 0; k < 2*B; ++k) local[k] = gate.product(rows[i+1][offset+k]);
            auto p = rss.reshare(std::move(local));
            for (size_t k = 0; k < 2*B; ++k) rows[i][offset+k] = rows[i][offset+k] + p[k];
        }
    }

public:
    Snapshot(RSS& rss, const Config& cfg, size_t e)
        : rss(rss), cfg(cfg), e(e), n(3*e), ell(bits_for(cfg.K)),
          compact(cfg.variant != "full" && e < cfg.K), B(compact ? e : cfg.K),
          flag(2*ell), md(flag+1), ms(md+B), sp(ms+B), sn(sp+B), dp(sn+B), dn(dp+B),
          rows(n, dn+B) {}

    void prepare(const Rows& edges, Report& result) {
        result.E = e;
        result.B = B;
        for (size_t i = 0; i < e; ++i) {
            std::copy_n(edges[i], 2*ell, rows[i]);
            for (size_t j = 0; j < 2; ++j) {
                auto copy = rows[(j+1)*e+i];
                auto id = edges[i]+(j == 0 ? ell : 0);
                std::copy_n(id, ell, copy);
                std::copy_n(id, ell, copy+ell);
                copy[flag] = rss.constant(1);
            }
        }
        if (compact) {
            expand(labels());
        } else {
            Rows bits(2*e, ell);
            for (size_t i = 0; i < e; ++i) {
                std::copy_n(edges[i]+ell, ell, bits[i]);
                std::copy_n(edges[i], ell, bits[i+e]);
            }
            expand(bits);
        }
    }

    void aggregate_both() {
        aggregate(Key::Source, md, sp);
        aggregate(Key::Destination, ms, dn);
    }

    void copy() {
        for (size_t i = 0; i < 2*e; ++i) {
            std::copy_n(rows[i]+sp, B, rows[i]+dp);
            std::copy_n(rows[i]+dn, B, rows[i]+sn);
        }
        propagate(Key::Source, sp);
        propagate(Key::Destination, dp);
    }

    void count(Report& result) {
        reorder(Key::Vertex);
        result.tuple_bytes = (rows.data.capacity()+rows.scratch.capacity())*sizeof(Share);
        Words local(2*e);
        for (size_t i = 0; i < e; ++i) {
            auto r = rows[2*e+i];
            for (size_t k = 0; k < B; ++k) {
                local[2*i]   += r[sn+k].product(r[dp+k]);
                local[2*i+1] += r[sp+k].product(r[dn+k]);
            }
        }
        auto dots = rss.reshare(std::move(local));
        for (size_t i = 0; i < e; ++i) {
            result.cycle_sum += dots[2*i].a;
            result.flow_sum += dots[2*i+1].a;
        }
    }
};
}

Report query(RSS& rss, Links& io, const Config& cfg, const Rows& edges) {
    Report result;
    if (!edges.n) return result;
    auto run = [&](size_t i, auto op) {
        auto bytes = io.bytes, rounds = io.rounds, sorts = rss.sorts;
        auto non_sort = rss.products-rss.sort_products;
        auto start = Clock::now();
        op();
        double elapsed = std::chrono::duration<double>(Clock::now()-start).count();
        result.stages[i] = {elapsed, io.bytes-bytes, io.rounds-rounds,
                            rss.products-rss.sort_products-non_sort, rss.sorts-sorts};
    };
    std::unique_ptr<Snapshot> s;
    run(0, [&]{ s = std::make_unique<Snapshot>(rss, cfg, edges.n); s->prepare(edges, result); });
    run(1, [&]{ s->aggregate_both(); });
    run(2, [&]{ s->copy(); });
    run(3, [&]{ s->count(result); });
    return result;
}
}
