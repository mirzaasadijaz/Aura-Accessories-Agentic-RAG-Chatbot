from aura.knowledge.documents import chunk_documents, load_documents, parse_document
from aura.knowledge.store import KeywordIndex, KnowledgeBase, RetrievedChunk, deduplicate


def test_front_matter_metadata(settings):
    docs = {d.doc_id: d for d in load_documents(settings.knowledge_dir)}
    shipping = docs["shipping-policy"]
    assert shipping.title == "Shipping Policy"
    assert shipping.source_url == "/demo#policy-shipping"
    assert shipping.category == "shipping"


def test_chunking_is_deterministic_and_sectioned(settings):
    docs = load_documents(settings.knowledge_dir)
    first = chunk_documents(docs)
    second = chunk_documents(docs)
    assert [c.id for c in first] == [c.id for c in second]
    assert all(c.metadata["section"] for c in first)
    assert all("Demonstration content" not in c.text for c in first)


def test_duplicate_documents_are_stored_once(settings):
    docs = load_documents(settings.knowledge_dir)
    assert len(chunk_documents(docs + docs)) == len(chunk_documents(docs))


def test_long_sections_split_with_bounded_size():
    body = "## Long\n" + "\n".join(f"Line {i} " + "word " * 30 for i in range(40))
    doc = parse_document(body, "long-doc")
    chunks = chunk_documents([doc], chunk_size=400, overlap=50)
    assert len(chunks) > 1
    assert all(len(c.text) < 400 + 80 for c in chunks)


def test_policy_retrieval_returns_correct_docs_with_sources(knowledge):
    cases = {
        "How long does shipping take?": "shipping-policy",
        "What is your return policy?": "return-policy",
        "When will I get my refund?": "refund-policy",
        "What US size is EU 38?": "size-guide",
        "How do I clean silver jewelry?": "product-care",
        "Which payment methods do you accept?": "faq",
    }
    for question, doc_id in cases.items():
        hits = knowledge.search(question)
        assert hits, question
        assert hits[0].metadata["doc_id"] == doc_id, question
        src = hits[0].source()
        assert src["title"] and src["section"] and src["url"].startswith("/demo#")


def test_unrelated_question_returns_no_policy(knowledge):
    assert knowledge.search("What is the capital of France?") == []
    assert knowledge.search("") == []


def test_deduplicate_by_id_and_text():
    a = RetrievedChunk("1", "Same text", {}, 1.0)
    b = RetrievedChunk("2", "same   TEXT", {}, 0.9)
    c = RetrievedChunk("1", "other", {}, 0.8)
    assert [h.id for h in deduplicate([a, b, c])] == ["1"]


def test_semantic_failure_falls_back_to_keyword(settings):
    kb = KnowledgeBase(settings.knowledge_dir, backend="keyword")
    kb.rebuild()

    class Broken:
        name = "broken"

        def query(self, text, k):
            raise RuntimeError("index offline")

    kb._semantic = Broken()
    assert kb.search("return window")[0].metadata["doc_id"] == "return-policy"


def test_keyword_index_threshold():
    index = KeywordIndex(min_score=100)
    index.build(chunk_documents([parse_document("## A\nShipping takes three days.", "x")]))
    assert index.query("shipping", 3) == []
