"""轻量聚类：字符 bigram Jaccard + 单链接，只产候选、不写盘、不调模型。

用途：grow 阶段对未命中映射的词做初分组，产出「候选新节点」供人工审阅。
纪律：
- 纯 Python3 标准库；确定性输出（词排序后并查集，label 用覆盖度打分 + 稳定平局规则）。
- 只返回候选结构，不写任何文件、不发网络、不调模型。
- 词数不足 / 过滤后为空 → 返回空列表，由调用方记为跳过，绝不伪造簇。
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

DEFAULT_THRESHOLD = 0.34
DEFAULT_MIN_TERMS = 2
DEFAULT_MIN_LEN = 2
DEFAULT_MAX_LEN = 20


def bigrams(term: str) -> set[str]:
    """字符 bigram 集合；空白剔除长度 <2 退化为单字符集合，空词为空集。"""
    norm = "".join(ch for ch in str(term).strip() if not ch.isspace())
    if not norm:
        return set()
    if len(norm) < 2:
        return {norm}
    return {norm[i:i + 2] for i in range(len(norm) - 1)}


def jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def filter_terms(
    terms: Iterable[Any],
    *,
    stop_words: Optional[Iterable[str]] = None,
    min_len: int = DEFAULT_MIN_LEN,
    max_len: int = DEFAULT_MAX_LEN,
) -> list[str]:
    """去空、去重、按长度与停用词过滤；保持输入顺序（确定性由调用方排序决定）。"""
    stops = {str(word).strip() for word in (stop_words or []) if str(word).strip()}
    out: list[str] = []
    seen: set[str] = set()
    for item in terms:
        term = str(item).strip() if item is not None else ""
        if not term or term in seen or term in stops:
            continue
        length = len(term)
        if length < min_len or length > max_len:
            continue
        seen.add(term)
        out.append(term)
    return out


def _coverage_labels(members: list[str], grams: list[set[str]], indexes: list[int]) -> str:
    """选覆盖度最高的词做候选 label；平局时短词优先，再按字典序，保证确定性。"""
    best = None
    for pos, idx in enumerate(indexes):
        score = sum(jaccard(grams[idx], grams[other]) for other in indexes if other != idx)
        candidate = (-score, len(members[pos]), members[pos])
        if best is None or candidate < best:
            best = candidate
    return members[pos] if best is None else best[2]


def cluster_terms(
    terms: Iterable[Any],
    *,
    threshold: float = DEFAULT_THRESHOLD,
    min_terms: int = DEFAULT_MIN_TERMS,
    stop_words: Optional[Iterable[str]] = None,
    min_len: int = DEFAULT_MIN_LEN,
    max_len: int = DEFAULT_MAX_LEN,
) -> list[dict]:
    """单链接聚类。返回 `[{label, terms, score}]`，按成员数降序、label 升序。

    相似度用字符 bigram Jaccard；并查集做单链接。规模仅数百词，O(n^2) 可接受。
    min_terms 不足直接返回空列表——不产候选、不伪造。
    """
    unique = sorted(
        filter_terms(terms, stop_words=stop_words, min_len=min_len, max_len=max_len)
    )
    if len(unique) < max(2, min_terms):
        return []
    grams = [bigrams(term) for term in unique]
    count = len(unique)
    parent = list(range(count))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for i in range(count):
        for j in range(i + 1, count):
            if jaccard(grams[i], grams[j]) >= threshold:
                union(i, j)

    grouped: dict[int, list[int]] = {}
    for idx in range(count):
        grouped.setdefault(find(idx), []).append(idx)

    clusters: list[dict] = []
    for indexes in grouped.values():
        members = [unique[idx] for idx in indexes]
        if len(members) < min_terms:
            continue
        label = _coverage_labels(members, grams, indexes)
        pairs = [
            jaccard(grams[indexes[a]], grams[indexes[b]])
            for a in range(len(indexes))
            for b in range(a + 1, len(indexes))
        ]
        score = round(sum(pairs) / len(pairs), 4) if pairs else 0.0
        clusters.append({"label": label, "terms": members, "score": score})
    clusters.sort(key=lambda item: (-len(item["terms"]), item["label"]))
    return clusters
