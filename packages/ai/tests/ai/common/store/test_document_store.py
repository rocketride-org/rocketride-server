"""
Unit tests for ai.common.store.document_store.DocumentStoreBase.createCollection.

Regression coverage for issue #1495: createCollection() must not silently proceed
to index documents when the driver's _createCollection() reports failure via a
bare `return False` (as opposed to raising).

Also checks concise setup and model-name errors for pipeline lanes and agent tools (#2476).
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ai.common.schema import Doc, DocMetadata, Question, QuestionType
from ai.common.store import DocumentStoreBase
from ai.common.store.document_store import VectorStoreToolMixin


class _ToolsOnOneStore(VectorStoreToolMixin):
    """The tool mixin as an IInstance carries it: the call's store and settings from the stand-in global."""

    def _store(self):
        return self.IGlobal.store

    @property
    def settings(self):
        return {'serverName': self.IGlobal.serverName}


class _FakeStore(DocumentStoreBase):
    """Minimal concrete DocumentStoreBase for exercising createCollection() in isolation."""

    def __init__(self, create_result):
        super().__init__('fake', {}, {})
        self._create_result = create_result
        # Shadow the concrete addChunks below with a mock so tests can assert on
        # the calls. The class-level definition is what satisfies the ABC.
        self.addChunks = MagicMock()

    def _doesCollectionExist(self):
        return False

    def _createCollection(self, vectorSize):
        if isinstance(self._create_result, Exception):
            raise self._create_result
        return self._create_result

    def addChunks(self, chunks, checkCollection=True):
        # Concrete implementation so the ABC is instantiable; each instance
        # replaces this with a MagicMock in __init__.
        return None

    def count_documents(self):
        return 0

    def searchKeyword(self, query, docFilter):
        return []

    def searchSemantic(self, query, docFilter):
        return []

    def get(self, docFilter, checkCollection=True):
        return []

    def getPaths(self, parent=None, offset=0, limit=1000):
        return {}

    def remove(self, objectIds):
        return None

    def markDeleted(self, objectIds):
        return None

    def markActive(self, objectIds):
        return None

    def render(self, objectId, callback):
        return None


def _make_docs():
    metadata = DocMetadata(objectId='obj', chunkId=0)
    doc = Doc(page_content='hello', metadata=metadata, embedding=[0.1, 0.2, 0.3], score=0.0)
    doc.embedding_model = 'test-model'
    return [doc]


def test_create_collection_raises_when_driver_returns_false():
    store = _FakeStore(create_result=False)

    # The whole point of #1495 is that the failure is *named*: the old behaviour
    # surfaced as a cryptic AttributeError from deep inside addChunks (e.g.
    # Chroma's "'NoneType' object has no attribute 'delete'"), far from the
    # driver that actually failed. Assert the message identifies the store, not
    # merely that something was raised.
    with pytest.raises(Exception, match='_FakeStore failed to create the vector collection'):
        store.createCollection(_make_docs())

    store.addChunks.assert_not_called()


def test_create_collection_succeeds_when_driver_returns_true():
    store = _FakeStore(create_result=True)

    assert store.createCollection(_make_docs()) is True
    store.addChunks.assert_called_once()


def test_create_collection_treats_none_as_success():
    # The check is deliberately `is False`, not falsy: store_weaviate,
    # store_postgres and rocketride_vector return nothing on success, and
    # treating their None as failure would break every one of them.
    store = _FakeStore(create_result=None)

    assert store.createCollection(_make_docs()) is True
    store.addChunks.assert_called_once()


def test_create_collection_propagates_driver_exception():
    store = _FakeStore(create_result=RuntimeError('boom'))

    with pytest.raises(RuntimeError, match='boom'):
        store.createCollection(_make_docs())

    store.addChunks.assert_not_called()


class _SwallowingStore(_FakeStore):
    """
    A driver shaped like store_astra: it catches every exception from the
    provider client, warns, and reports failure by returning False.

    nodes/src/nodes/store_astra/astra_db.py does exactly this, so the real
    provider error never reaches the base at all -- `is False` is the only
    signal left that anything went wrong.
    """

    def __init__(self):
        super().__init__(create_result=None)

    def _createCollection(self, vectorSize):
        try:
            raise RuntimeError('provider rejected the collection definition')
        except Exception:
            # Swallowed and downgraded to a bool, exactly as the driver does.
            return False


def test_create_collection_catches_a_driver_that_swallows_its_own_error():
    store = _SwallowingStore()

    with pytest.raises(Exception, match='_SwallowingStore failed to create the vector collection'):
        store.createCollection(_make_docs())

    store.addChunks.assert_not_called()


# ---------------------------------------------------------------------------
# Refusals say what is wrong and what to do (#2476)
# ---------------------------------------------------------------------------


class _ExistingCollectionStore(_FakeStore):
    """A store whose collection already exists, holding ``control_docs`` setup records."""

    def __init__(self, control_docs):
        super().__init__(create_result=True)
        self._control_docs = control_docs

    def _doesCollectionExist(self):
        return True

    def get(self, docFilter, checkCollection=True):
        return self._control_docs


def _control_doc():
    """The setup record createCollection writes: model name and vector size."""
    return Doc(
        page_content='',
        metadata=DocMetadata(objectId='schema', chunkId=0, vectorSize=3, modelName='test-model', isDeleted=True),
    )


@pytest.mark.parametrize('found', [[], [_control_doc(), _control_doc()]], ids=['missing', 'duplicated'])
def test_a_collection_without_one_setup_record_says_how_to_recover(found):
    store = _ExistingCollectionStore(control_docs=found)
    with pytest.raises(Exception) as excinfo:
        store.doesCollectionExist()
    assert str(excinfo.value) == (
        f'Error checking collection: Collection setup record is missing or invalid (found {len(found)}, expected 1). '
        'Choose a new collection or table name.'
    )


def test_a_document_with_a_vector_but_no_model_name_is_refused_when_the_collection_exists():
    store = _ExistingCollectionStore(control_docs=[_control_doc()])
    docs = _make_docs()
    docs[0].embedding_model = None
    with pytest.raises(Exception) as excinfo:
        store.createCollection(docs)
    assert str(excinfo.value) == (
        'Documents are missing an embedding model name. Check the embedding configuration '
        'or supply vectors with their model name.'
    )
    store.addChunks.assert_not_called()


def test_a_question_without_a_model_name_identifies_the_missing_metadata():
    store = _FakeStore(create_result=True)
    store.searchSemantic = MagicMock()
    question = Question(type=QuestionType.SEMANTIC)
    question.addQuestion('what is in the documents?')
    question.questions[0].embedding = [0.1, 0.2, 0.3]
    with pytest.raises(Exception) as excinfo:
        store.dispatchSearch(MagicMock(), question)
    assert str(excinfo.value) == (
        'Question has no embedding model name. Embed questions with the same model as the stored documents.'
    )
    store.searchSemantic.assert_not_called()


def test_tool_upsert_missing_model_name_does_not_prescribe_lane_wiring():
    # Tool calls compute their own embeddings; an embedder that omits its model
    # name reaches the same base error as a pipeline write. Preserve the tool's
    # failure response and give guidance that applies to both entry points.
    store = _ExistingCollectionStore(control_docs=[_control_doc()])
    store.addChunks.side_effect = store.createCollection
    tools = _ToolsOnOneStore()
    tools.IGlobal = SimpleNamespace(
        store=store, serverName='test', embed_query=lambda text: [0.1, 0.2, 0.3], embed_model_name=None
    )
    result = tools.upsert({'documents': [{'content': 'hello', 'object_id': 'obj'}]})
    assert result['success'] is False
    assert result['error'] == (
        'Documents are missing an embedding model name. Check the embedding configuration '
        'or supply vectors with their model name.'
    )


def _assert_says_to_embed_documents(message):
    assert message == 'Documents have no embedding vectors. Configure embeddings before writing to the store.'


def _assert_says_the_documents_model_name_is_missing(message):
    assert message == (
        'Documents are missing an embedding model name. Check the embedding configuration '
        'or supply vectors with their model name.'
    )


# ---------------------------------------------------------------------------
# The embedding refusals are reached before anything else (#2476)
# ---------------------------------------------------------------------------


def _doc(embedding, model):
    """A document with the given vector and model name; ``None`` leaves the field at its default, None."""
    doc = Doc(page_content='hello', metadata=DocMetadata(objectId='obj', chunkId=0))
    if embedding is not None:
        doc.embedding = embedding
    doc.embedding_model = model
    return doc


_NO_VECTOR_OR_MODEL_BATCHES = {
    # A document that never went through an embedding node: no vector, no model.
    'no-vector-no-model': ([_doc(None, None)], _assert_says_to_embed_documents),
    'model-no-vector': ([_doc(None, 'test-model')], _assert_says_to_embed_documents),
    # An empty vector is as useless as a missing one, and a store must not size a collection by it.
    'empty-vector': ([_doc([], 'test-model')], _assert_says_to_embed_documents),
    'vector-no-model': ([_doc([0.1, 0.2, 0.3], None)], _assert_says_the_documents_model_name_is_missing),
    # The first document is fine; a later one is not.
    'second-has-no-vector': (
        [_doc([0.1, 0.2, 0.3], 'test-model'), _doc(None, 'test-model')],
        _assert_says_to_embed_documents,
    ),
    'second-has-no-model': (
        [_doc([0.1, 0.2, 0.3], 'test-model'), _doc([0.1, 0.2, 0.3], None)],
        _assert_says_the_documents_model_name_is_missing,
    ),
}


@pytest.mark.parametrize(
    ('documents', 'assert_message'),
    _NO_VECTOR_OR_MODEL_BATCHES.values(),
    ids=_NO_VECTOR_OR_MODEL_BATCHES.keys(),
)
def test_a_new_collection_is_not_created_for_documents_missing_a_vector_or_model(documents, assert_message):
    # Before, a missing vector failed with "object of type 'NoneType' has no
    # len()", and a vector without a model created the collection and wrote its
    # setup record with that missing model before refusing.
    store = _FakeStore(create_result=True)
    store._createCollection = MagicMock(return_value=True)

    with pytest.raises(Exception) as excinfo:
        store.createCollection(documents)

    assert_message(str(excinfo.value))
    store._createCollection.assert_not_called()
    store.addChunks.assert_not_called()
    assert store.modelName == ''


def test_a_document_without_a_vector_is_refused_when_the_collection_exists():
    # The model matches the collection's, so before this reached len(None).
    store = _ExistingCollectionStore(control_docs=[_control_doc()])

    with pytest.raises(Exception) as excinfo:
        store.createCollection([_doc(None, 'test-model')])

    _assert_says_to_embed_documents(str(excinfo.value))
    store.addChunks.assert_not_called()


def test_a_document_with_an_empty_vector_is_refused_when_the_collection_exists():
    store = _ExistingCollectionStore(control_docs=[_control_doc()])

    with pytest.raises(Exception) as excinfo:
        store.createCollection([_doc([], 'test-model')])

    _assert_says_to_embed_documents(str(excinfo.value))
    store.addChunks.assert_not_called()


def _semantic_question(embedding, model):
    question = Question(type=QuestionType.SEMANTIC)
    question.addQuestion('what is in the documents?')
    question.questions[0].embedding = embedding
    question.questions[0].embedding_model = model
    return question


def test_a_question_with_a_model_name_but_no_vector_says_to_embed_it():
    # Before, only the model name was checked, so the store's own search ran
    # without a vector.
    store = _FakeStore(create_result=True)
    store.searchSemantic = MagicMock(return_value=[])

    with pytest.raises(Exception) as excinfo:
        store.dispatchSearch(MagicMock(), _semantic_question(None, 'test-model'))

    assert str(excinfo.value) == (
        'Question has no embedding vector. Embed questions with the same model as the stored documents.'
    )
    store.searchSemantic.assert_not_called()


def test_a_question_with_an_empty_vector_says_to_embed_it():
    # An empty vector reached the store's search, which found nothing instead of saying why.
    store = _FakeStore(create_result=True)
    store.searchSemantic = MagicMock(return_value=[])

    with pytest.raises(Exception) as excinfo:
        store.dispatchSearch(MagicMock(), _semantic_question([], 'test-model'))

    assert str(excinfo.value) == (
        'Question has no embedding vector. Embed questions with the same model as the stored documents.'
    )
    store.searchSemantic.assert_not_called()


def test_a_question_with_a_vector_and_a_model_name_is_searched():
    store = _FakeStore(create_result=True)
    store.searchSemantic = MagicMock(return_value=[])

    store.dispatchSearch(MagicMock(), _semantic_question([0.1, 0.2, 0.3], 'test-model'))

    store.searchSemantic.assert_called_once()


# ---------------------------------------------------------------------------
# The question's pending documents are part of what the store emits
# ---------------------------------------------------------------------------


class _FindingStore(_FakeStore):
    """A store whose keyword search finds one document."""

    def searchKeyword(self, query, docFilter):
        return [Doc(page_content='found by the store', score=0.8, metadata=DocMetadata(objectId='f', chunkId=0))]


def _store_node(listeners):
    """The store node dispatchSearch writes through, with these lanes wired."""
    node = MagicMock()
    node.instance.getListeners.return_value = listeners
    return node


def _sent_keyword_question():
    """
    A keyword question carrying one document, parsed as the data connection parses a client's request.

    Returns:
        The question the pipeline receives from the data connection's questions lane.
    """
    from ai.modules.data.data_conn import DataConn

    sent = {
        'type': 'keyword',
        'questions': [{'text': 'refund policy'}],
        'documents': [
            {
                'page_content': 'a document sent with the question',
                'score': 1.0,
                'metadata': {'objectId': 'c', 'chunkId': 0},
            }
        ],
    }
    received = []

    # A connection with its constructor bypassed: _write_sync reads only these
    conn = DataConn.__new__(DataConn)
    conn.debug_message = lambda *args, **kwargs: None
    conn._reset_pipe_activity = lambda conn_pipe: None

    # The pipe stand-in keeps the parsed question. Its caller is the pipe's server stamp, none here: the question
    # carries no inline media, so the questions lane stores nothing in a caller's .tmp (question_of)
    conn_pipe = SimpleNamespace(
        pipe=SimpleNamespace(writeQuestions=received.append),
        lane='questions',
        mime_type='application/rocketride-question',
        written=0,
        has_failed=False,
        caller=None,
    )
    conn._write_sync(conn_pipe, json.dumps(sent).encode('utf-8'))
    return received[0]


def test_the_questions_pending_documents_are_emitted_with_what_the_store_found():
    """The documents the question holds are pending input of the search: emitted with what was found, by score."""
    store = _FindingStore(create_result=True)
    node = _store_node(['documents', 'answers'])

    store.dispatchSearch(node, _sent_keyword_question())

    (emitted,) = node.instance.writeDocuments.call_args[0]
    assert [doc.page_content for doc in emitted] == ['a document sent with the question', 'found by the store']
    (answer,) = node.instance.writeAnswers.call_args[0]
    assert 'a document sent with the question' in answer.getText()


def test_a_question_encoded_with_another_model_is_refused():
    store = _ExistingCollectionStore(control_docs=[_control_doc()])
    store.searchSemantic = MagicMock(return_value=[])

    with pytest.raises(Exception, match='collection uses test-model but the question was encoded with other-model'):
        store.dispatchSearch(MagicMock(), _semantic_question([0.1, 0.2, 0.3], 'other-model'))

    store.searchSemantic.assert_not_called()


def _search_results(store, question):
    pSelf = MagicMock()
    pSelf.instance.getListeners.return_value = ['documents']
    store.dispatchSearch(pSelf, question)
    return pSelf.instance.writeDocuments.call_args.args[0]


def test_a_full_document_keeps_its_best_chunk_score():
    # A later, lower-scoring chunk of the same object replaced the entry and its score.
    store = _FakeStore(create_result=True)
    store.searchSemantic = MagicMock(
        return_value=[
            Doc(page_content='a', metadata=DocMetadata(objectId='obj', chunkId=0), score=0.6),
            Doc(page_content='b', metadata=DocMetadata(objectId='obj', chunkId=1), score=0.9),
            Doc(page_content='c', metadata=DocMetadata(objectId='obj', chunkId=2), score=0.3),
        ]
    )
    question = _semantic_question([0.1, 0.2, 0.3], 'test-model')
    question.filter.fullDocuments = True

    docs = _search_results(store, question)

    assert [doc.score for doc in docs] == [0.9]


def test_a_get_question_returns_documents_below_the_search_threshold():
    # GET results carry no similarity, so the search threshold dropped every one of them.
    store = _FakeStore(create_result=True)
    store.get = MagicMock(
        return_value=[Doc(page_content='a', metadata=DocMetadata(objectId='obj', chunkId=0), score=0)]
    )

    docs = _search_results(store, Question(type=QuestionType.GET))

    assert [doc.metadata.objectId for doc in docs] == ['obj']


def test_a_keyword_question_returns_matches_below_the_search_threshold():
    # Keyword matches carry no similarity: a driver gives them 0 or a fetch score, and the threshold dropped them.
    store = _FakeStore(create_result=True)
    store.threshold_search = 0.7
    store.searchKeyword = MagicMock(
        return_value=[
            Doc(page_content='red fox', metadata=DocMetadata(objectId='a', chunkId=0), score=0.0),
            Doc(page_content='red car', metadata=DocMetadata(objectId='b', chunkId=0), score=-0.2),
        ]
    )
    question = Question(type=QuestionType.KEYWORD)
    question.addQuestion('red')

    docs = _search_results(store, question)

    assert sorted(doc.metadata.objectId for doc in docs) == ['a', 'b']


@pytest.mark.parametrize('found', [[], [_control_doc(), _control_doc()]], ids=['missing', 'duplicated'])
def test_a_semantic_question_searches_a_collection_whose_model_cannot_be_read(found):
    # Such a collection is read by every other path; the unreadable model skips the check, not the search.
    store = _ExistingCollectionStore(control_docs=found)
    store.searchSemantic = MagicMock(return_value=[])

    store.dispatchSearch(MagicMock(), _semantic_question([0.1, 0.2, 0.3], 'other-model'))

    store.searchSemantic.assert_called_once()


def test_the_collections_model_is_read_once_for_several_questions():
    store = _ExistingCollectionStore(control_docs=[_control_doc()])
    store.get = MagicMock(return_value=[_control_doc()])
    question = _semantic_question([0.1, 0.2, 0.3], 'test-model')
    question.addQuestion('and what else?')
    question.questions[1].embedding = [0.3, 0.2, 0.1]
    question.questions[1].embedding_model = 'test-model'

    store.dispatchSearch(MagicMock(), question)
    store.dispatchSearch(MagicMock(), question)

    assert store.get.call_count == 1


def test_a_cached_model_is_read_again_before_a_refusal():
    # The collection was recreated with another model since the store last read it.
    store = _ExistingCollectionStore(control_docs=[_control_doc()])
    store.modelName = 'old-model'
    store._questionModelRead = True
    store.searchSemantic = MagicMock(return_value=[])

    store.dispatchSearch(MagicMock(), _semantic_question([0.1, 0.2, 0.3], 'test-model'))

    store.searchSemantic.assert_called_once()


def test_a_question_for_a_deleted_collection_is_not_refused_on_its_old_model():
    store = _FakeStore(create_result=True)
    store.modelName = 'old-model'
    store._questionModelRead = True
    store.searchSemantic = MagicMock(return_value=[])

    store.dispatchSearch(MagicMock(), _semantic_question([0.1, 0.2, 0.3], 'test-model'))

    store.searchSemantic.assert_called_once()


def test_a_text_question_by_the_same_clip_model_under_its_other_name_searches_image_vectors():
    clip = _control_doc()
    clip.metadata.modelName = 'openai/clip-vit-base-patch16'
    store = _ExistingCollectionStore(control_docs=[clip])
    store.searchSemantic = MagicMock(return_value=[])

    store.dispatchSearch(MagicMock(), _semantic_question([0.1, 0.2, 0.3], 'sentence-transformers/clip-ViT-B-16'))

    store.searchSemantic.assert_called_once()


def test_the_model_a_driver_names_to_the_existence_check_is_compared():
    # Seven drivers pass the question's model from searchSemantic; the base ignored it.
    store = _ExistingCollectionStore(control_docs=[_control_doc()])

    assert store.doesCollectionExist('test-model') is True
    with pytest.raises(Exception, match='collection uses test-model but the question was encoded with other-model'):
        store.doesCollectionExist('other-model')


def test_a_later_question_with_another_model_is_refused_after_the_model_was_read():
    store = _ExistingCollectionStore(control_docs=[_control_doc()])
    store.searchSemantic = MagicMock(return_value=[])
    store.dispatchSearch(MagicMock(), _semantic_question([0.1, 0.2, 0.3], 'test-model'))

    with pytest.raises(Exception, match='collection uses test-model but the question was encoded with other-model'):
        store.dispatchSearch(MagicMock(), _semantic_question([0.1, 0.2, 0.3], 'other-model'))


def test_a_failed_read_of_the_collections_model_is_tried_again_on_the_next_question():
    store = _ExistingCollectionStore(control_docs=[_control_doc()])
    store.searchSemantic = MagicMock(return_value=[])
    store.get = MagicMock(side_effect=[Exception('store unreachable'), [_control_doc()]])
    store.dispatchSearch(MagicMock(), _semantic_question([0.1, 0.2, 0.3], 'other-model'))

    with pytest.raises(Exception, match='collection uses test-model but the question was encoded with other-model'):
        store.dispatchSearch(MagicMock(), _semantic_question([0.1, 0.2, 0.3], 'other-model'))


class _PermissionedStore(_FakeStore):
    """A store whose get applies the filter as drivers do: object, table, permission, parent, node and trash."""

    def __init__(self, chunks):
        super().__init__(create_result=True)
        self._chunks = chunks

    def get(self, docFilter, checkCollection=True):
        found = []
        for chunk in self._chunks:
            meta = chunk.metadata
            if docFilter.objectIds and meta.objectId not in docFilter.objectIds:
                continue
            if docFilter.isTable is not None and meta.isTable != docFilter.isTable:
                continue
            if docFilter.tableIds and meta.tableId not in docFilter.tableIds:
                continue
            if docFilter.permissions is not None and meta.permissionId not in docFilter.permissions:
                continue
            if docFilter.parents is not None and meta.parent not in docFilter.parents:
                continue
            if docFilter.parent is not None and meta.parent != docFilter.parent:
                continue
            if docFilter.nodeId is not None and meta.nodeId != docFilter.nodeId:
                continue
            # Drivers read only active chunks unless the filter asks for the trash
            if bool(meta.isDeleted) != bool(docFilter.isDeleted):
                continue
            found.append(chunk.model_copy(deep=True))
        return found


@pytest.mark.parametrize('isTable', [False, True], ids=['full-document', 'full-table'])
@pytest.mark.parametrize(
    'question_filter, shown, hidden',
    [
        ({'permissions': [1]}, {'permissionId': 1}, {'permissionId': 2}),
        ({'parents': ['/open']}, {'parent': '/open'}, {'parent': '/restricted'}),
        ({'parent': '/open'}, {'parent': '/open'}, {'parent': '/restricted'}),
        ({'nodeId': 'node-a'}, {'nodeId': 'node-a'}, {'nodeId': 'node-b'}),
        ({'isDeleted': True}, {'isDeleted': True}, {'isDeleted': False}),
    ],
    ids=['permissions', 'parents', 'parent', 'nodeId', 'isDeleted'],
)
def test_a_full_read_joins_only_the_chunks_the_question_may_see(isTable, question_filter, shown, hidden):
    # One object whose two chunks differ in one filtered field: the second read must keep the question's filter.
    store = _PermissionedStore(
        [
            Doc(
                page_content='open ',
                metadata=DocMetadata(objectId='obj', chunkId=0, isTable=isTable, tableId=0, **shown),
                score=0,
            ),
            Doc(
                page_content='restricted',
                metadata=DocMetadata(objectId='obj', chunkId=1, isTable=isTable, tableId=0, **hidden),
                score=0,
            ),
        ]
    )
    question = Question(type=QuestionType.GET)
    for name, value in {**question_filter, ('fullTables' if isTable else 'fullDocuments'): True}.items():
        setattr(question.filter, name, value)

    docs = _search_results(store, question)

    assert [doc.page_content for doc in docs] == ['open ']
