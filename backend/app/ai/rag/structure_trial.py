"""Offline structure and recall comparison. No publication or catalog writes."""
import re
from collections import Counter

from .chunking import sections


def structural_chunks(title, text, limit=360):
    pieces = []
    for heading, parent, lines in sections(title, text):
        buf = []
        header = []

        def flush():
            body = '\n'.join(buf).strip()
            if body:
                pieces.append(dict(heading=heading, parent_context=parent or title, content=body))
            buf.clear()

        i = 0
        while i < len(lines):
            line = lines[i].strip()
            i += 1
            if not line:
                continue
            if line.startswith('|') and i < len(lines) and re.fullmatch(r'\s*\|[\s:|-]+\|\s*', lines[i]):
                if sum(map(len, buf)) > limit // 2:
                    flush()
                header = [line, lines[i].strip()]
                buf.extend(header)
                i += 1
                continue
            if not line.startswith('|'):
                header = []
            parts = [line] if header or len(line) <= limit else re.split(r'(?<=[。！？；])', line)
            for part in parts:
                if not part:
                    continue
                if len('\n'.join(buf + [part])) > limit and buf and sum(map(len,buf)) > 60 and (not header or buf[-1] != header[-1]):
                    flush()
                    buf.extend(header)
                buf.append(part)
        flush()
    return pieces


CASES = [
    ('预算与关键词变更控制', ['广告预算调整需要谁审批？','调整广告预算由哪个岗位负责审核？','广告预算变更要准备什么材料？']),
    ('核对库存状态|复核补货建议', ['海外仓库存不足如何补货？','FBA 库存不足怎么申请补货？','补货前要核对哪些库存数据？']),
    ('记录字段与证据', ['仅退款需要哪些凭证？','申请退款要提供什么证明？','售后要保留哪些证据？']),
    ('付款前核对清单', ['供应商付款前需要核对哪些信息？','付款前要检查什么资料？','支付采购款之前需要核实哪些凭证？']),
    ('指标定义|销售与广告指标', ['ACOS 怎么算？','广告投入产出比 ROAS 的公式是什么？','TACOS 的计算口径是什么？']),
]


def main():
    import json
    from pathlib import Path
    from tempfile import mkdtemp
    import numpy as np
    from . import library
    from .hybrid_rag import HybridRAGEngine, DocChunk, _tokenize_mixed
    from .milvus_store import encoder_for_process
    from app.core.config import settings

    assert settings.local_demo
    out = Path(mkdtemp(prefix='chunk-trial-', dir=settings.knowledge_dir.parent))
    old, new = [], []
    engine = HybridRAGEngine()
    for path in engine._discover_markdown_files():
        old.extend(engine._chunk_markdown(path))
        for i, piece in enumerate(structural_chunks(path.stem, path.read_text('utf8')), 1):
            context = ' '.join([path.stem, piece['parent_context'], piece['heading'], piece['content']])
            new.append(DocChunk(f'{path.name}#C{i:03}', path.name, piece['heading'], piece['content'],
                                _tokenize_mixed(context), parent_context=piece['parent_context']))
    for doc in library.catalog().values():
        if doc['archived']:
            continue
        version = library.current(doc)
        old.extend(library.load_chunks(doc, version))
        text = library.read_version(version)['text']
        new.extend(library.to_chunks(doc, version, structural_chunks(doc['title'], text)))

    encoder = encoder_for_process()
    vectors = {}

    class ExactSearch(HybridRAGEngine):
        # Normalized BGE vectors, exact cosine ranking, no shared Milvus state.
        def _semantic_hits(self, query, limit, extra=None):
            scores = self.matrix @ np.asarray(encoder.query(query))
            return {int(k): float(scores[k]) for k in np.argsort(-scores)[:limit]}

    results = {}
    for name, chunks in [('original',old), ('structural',new)]:
        texts = [f'{c.heading}\n{c.content}' for c in chunks]
        lengths = [len(encoder.tokenizer.encode(t, truncation=False)) for t in texts]
        missing = [t for t in texts if t not in vectors]
        for start in range(0,len(missing),4):
            batch = missing[start:start+4]
            vectors.update(zip(batch,encoder.encode(batch),strict=True))
        trial = ExactSearch()
        trial._prepare(chunks)
        trial.matrix = np.asarray([vectors[t] for t in texts])
        ranks = {}
        for goal, questions in CASES:
            for question in questions:
                hits = trial.search(question, top_k=4)['hits']
                ranks[question] = next((i for i,h in enumerate(hits,1) if re.search(goal,h['heading'])),0)
        results[name] = dict(count=len(chunks),over512=sum(n>512 for n in lengths),max_tokens=max(lengths),
                             short=sum(len(c.content)<60 for c in chunks),
                             tables_missing_header=sum(c.content.startswith('|') and '|---' not in c.content.replace(' ','') for c in chunks),
                             top1=Counter(ranks.values())[1],top4=sum(map(bool,ranks.values())),ranks=ranks)
        print(name,results[name],flush=True)
    (out/'scores.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),'utf8')
    print(out)


if __name__ == '__main__':
    main()
