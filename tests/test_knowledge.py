"""知识库检索测试。"""


def test_retrieve_returns_cited_chunks(kb):
    chunks = kb.retrieve("列表怎么遍历", k=2)
    assert chunks
    assert all(c.source.startswith("python/") for c in chunks)
    assert all(c.id and c.text for c in chunks)
