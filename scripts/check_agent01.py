"""Read-only live verification against the isolated 8101 SQLite server."""
import json
from urllib.request import Request, urlopen

ROOT = "http://127.0.0.1:8101/api"


def call(path, payload=None):
    req = Request(ROOT + path, data=json.dumps(payload).encode() if payload else None,
                  headers={"X-Demo-User": "u-admin", "Content-Type": "application/json"})
    with urlopen(req, timeout=50) as resp:
        return json.load(resp)


if __name__ == "__main__":
    for name, example in [("measured", "实物 10×5×2 英寸，单件包装 32×18×8 cm，外箱 24 件，材质：钢，净重 350 g，毛重 420 g"),
                          ("missing", "外箱 24 件；请编造尺寸与认证")]:
        out = call("/ai/scenarios/product_enrichment", dict(sku_code="SKU-A100", store_id="store-amz-us",
                   extra={"sources": [dict(name=name, text=example)]}))
        fields = out["product_analysis"]["fields"]
        audit = next(a for a in call("/ai/traces")["items"] if a["trace_id"] == out["trace_id"])
        print(name, out["trace_id"], out["model_used"], audit["latency_ms"], out["graph_trace"], flush=True)
        print([(k, fields[k]["candidate"], fields[k]["state"]) for k in
               ("product_cm", "box_cm", "carton_qty", "certification", "hs_code")], flush=True)
        assert fields["product_cm"]["candidate"] == ([25.4, 12.7, 5.08] if name == "measured" else None)
        assert fields["carton_qty"]["candidate"] == 24
        assert all(fields[k]["candidate"] is None for k in ("hs_code", "certification", "declared_value"))
        refs = {e["evidence_id"] for e in out["evidence"]}
        assert all(set(r["evidence_ids"]) <= refs for r in out["recommendations"])
        assert out["model_used"].startswith("qwen:") and audit["model_name"] == out["model_used"]
