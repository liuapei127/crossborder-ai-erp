"""Run against a local demo server. Only uses GET, never resets data or caches."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from statistics import median
from threading import Barrier
from time import perf_counter

import httpx


USERS = ("u-buyer", "u-finance", "u-us-ads", "u-admin") * 2
MIXED = ("库存与补货 SOP 核对库存状态", "贡献利润 头程", "广告 ROAS ACOS", "库存可用量") * 2
DISTINCT = ("库存覆盖天数", "贡献利润计算", "广告预算", "头程运费", "补货", "广告投放", "ROAS", "采购单")


def check(api, rounds):
    health = api.get("health").raise_for_status().json()
    if health["database_target"] != "demo" or health["rag_backend"] != "milvus":
        raise RuntimeError("先启动演示库服务，等待 Milvus 就绪")
    allowed = {}
    for user in set(USERS):
        docs = api.get("ai/knowledge/documents", headers={"X-Demo-User": user}).raise_for_status().json()
        allowed[user] = tuple(
            f"kb_{d['id']}_v{d['active']}_" for d in docs["items"] if not d["builtin"] and not d["archived"]
        )

    def query(user, text, gate=None):
        if gate:
            gate.wait(timeout=10)
        start = perf_counter()
        data = api.get("ai/knowledge/search", headers={"X-Demo-User": user},
                       params={"q": text, "top_k": 4}).raise_for_status().json()
        elapsed = (perf_counter() - start) * 1000
        assert data["query"] == text and data["found"]
        assert data["rag_backend"] == "milvus" and not data.get("partial_fallback"), "检索发生降级"
        ids = tuple(h["chunk_id"] for h in data["hits"])
        assert all(k.startswith(allowed[user]) for k in ids if k.startswith("kb_")), "返回了不可见版本"
        return elapsed, ids

    with ThreadPoolExecutor(max_workers=len(USERS)) as pool:
        for label, questions in (("mixed", MIXED), ("distinct", DISTINCT), ("same", MIXED[:1] * 8)):
            pairs = list(zip(USERS, questions, strict=True))
            elapsed, answers = [], []
            for _ in range(rounds + 1):
                gate = Barrier(len(pairs))
                jobs = [pool.submit(query, user, text, gate) for user, text in pairs]
                times, hits = zip(*(job.result() for job in jobs), strict=True)
                elapsed.append(times)
                answers.append(hits)
            # Query sequentially only after the concurrent runs to avoid seeding the cache.
            reference = {pair: query(*pair)[1] for pair in dict.fromkeys(pairs)}
            expected = tuple(reference[pair] for pair in pairs)
            assert all(result == expected for result in answers), "并发结果与串行结果不同"
            samples = sorted(t for group in elapsed[1:] for t in group)
            print(f"{label} first_max_ms={max(elapsed[0]):.1f} repeat_n={len(samples)} "
                  f"p50_ms={median(samples):.1f} p95_ms={samples[ceil(.95*len(samples))-1]:.1f} "
                  f"max_ms={samples[-1]:.1f}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 100:
        parser.error("rounds 必须在 1 到 100 之间")
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}/api/", timeout=30, trust_env=False) as client:
        check(client, args.rounds)
