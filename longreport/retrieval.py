"""Optional offline ranking for the manual text picker. No evidence is auto-selected."""
from functools import lru_cache
from heapq import nlargest
from pathlib import Path
import re
from threading import Lock

from . import matching


_INFERENCE = Lock()
_SHORTLIST = 32
_TOP = 8


@lru_cache(maxsize=2)
def _load(path, device, rerank):
    if not Path(path).is_dir():
        raise RuntimeError('本机模型目录不存在。')
    from transformers import AutoModel, AutoModelForSequenceClassification, AutoTokenizer

    cls = AutoModelForSequenceClassification if rerank else AutoModel
    opts = dict(local_files_only=True, trust_remote_code=False)
    tokenizer = AutoTokenizer.from_pretrained(path, **opts)
    model = cls.from_pretrained(path, weights_only=True, **opts).to(device).eval()
    return tokenizer, model


@lru_cache(maxsize=4)
def _rank(query, snippets, embedding, reranker):
    # Cache only short input windows and their ordering for repeated pages of a search.
    import torch
    order = list(range(len(snippets)))
    opts = dict(return_tensors='pt', padding=True, truncation=True, max_length=160)
    with torch.inference_mode():
        if embedding:
            tokenizer, model = _load(*embedding, False)
            inputs = (query, *snippets)
            vectors = []
            for i in range(0, len(inputs), 8):
                batch = tokenizer(list(inputs[i:i+8]), **opts).to(embedding[1])
                vectors.append(model(**batch).last_hidden_state[:, 0])
            matrix = torch.nn.functional.normalize(torch.cat(vectors), dim=1)
            scores = (matrix[1:] @ matrix[0]).tolist()
            order.sort(key=scores.__getitem__, reverse=True)
        if reranker:
            tokenizer, model = _load(*reranker, True)
            top = order[:_TOP]
            pairs = tokenizer([query] * len(top), [snippets[i] for i in top], **opts).to(reranker[1])
            scores = model(**pairs).logits.flatten().tolist()
            if len(scores) != len(top):
                raise RuntimeError('重排模型应为每个候选项返回一个分数。')
            order[:_TOP] = [top[i] for i in sorted(range(len(top)), key=scores.__getitem__, reverse=True)]
    return order


def _model(config):
    return (config['model_path'], config['device']) if config['enabled'] else None


def search(index, q, offset, embedding, reranker):
    """Keep all literal hits first. Limit inference even for many sheets or long PDFs."""
    query = q.strip().casefold()
    terms = query.split()
    exact, others = [], []
    for item in index.items.values():
        if item['kind'] != 'text':
            continue
        doc = f"{item['name']} {item['location']} {item['text']}".casefold()
        if all(term in doc for term in terms):
            exact.append(item)
        elif item['text'].strip():
            others.append(item)
    results = exact
    if query and (embedding['enabled'] or reranker['enabled']):
        # On large projects preselect by query words and adjacent Chinese characters.
        # No overlap means no shortlist, rather than guessing by file or row order.
        if len(exact) + len(others) > _SHORTLIST:
            keywords = set(re.findall(r'[a-z0-9]+', query[:160]))
            keywords.update(re.findall(r'(?=([\u3400-\u9fff]{2}))', query[:160]))
            def overlap(item):
                text = item['text'].casefold()
                return sum(word in text for word in keywords)
            ranked = nlargest(max(0, _SHORTLIST - len(exact)), others, key=overlap)
            others = [item for item in ranked if overlap(item)]
        pool = exact[:_SHORTLIST] + others
        if pool:
            snippets = tuple(item['text'][:640] for item in pool)
            try:
                with _INFERENCE:
                    order = _rank(query[:160], snippets, _model(embedding), _model(reranker))
            except Exception as exc:
                raise RuntimeError('本地检索模型不可用，请检查模型目录、设备和可选依赖。') from exc
            literal = [pool[i] for i in order if i < len(exact)]
            related = [pool[i] for i in order if i >= len(exact)]
            results = literal + exact[_SHORTLIST:] + related[:_TOP]
    page = []
    for i, item in enumerate(results[offset:offset+30], offset):
        entry = matching.describe(item)
        if i >= len(exact):
            entry['location'] += ' · 相近候选，需复核'
        page.append(entry)
    return dict(items=page, total=len(results))
