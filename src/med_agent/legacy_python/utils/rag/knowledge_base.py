import json
import os
import re
import hashlib
import yaml
from collections import Counter
from datetime import datetime
from typing import List, Dict, Optional, Tuple
from pathlib import Path


class DocumentLoader:
    def __init__(self, logger=None):
        self.logger = logger

    def load_markdown(self, file_path: str) -> List[Dict]:
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        category = Path(file_path).parent.name
        filename = Path(file_path).stem
        return [{
            'content': content,
            'metadata': {
                'source': file_path,
                'category': category,
                'filename': filename
            }
        }]

    def load_json(self, file_path: str) -> List[Dict]:
        with open(file_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        category = Path(file_path).parent.name
        results = []
        if isinstance(data, list):
            for item in data:
                results.append({
                    'content': item.get('content', str(item)),
                    'metadata': {
                        'source': file_path,
                        'category': category,
                        **item.get('metadata', {})
                    }
                })
        elif isinstance(data, dict):
            results.append({
                'content': json.dumps(data, ensure_ascii=False),
                'metadata': {
                    'source': file_path,
                    'category': category
                }
            })
        return results

    def load_directory(self, dir_path: str) -> List[Dict]:
        documents = []
        if not os.path.exists(dir_path):
            if self.logger:
                _log_warn(self.logger, f'Knowledge base directory not found: {dir_path}')
            return documents
        for root, dirs, files in os.walk(dir_path):
            for filename in files:
                # The graph has its own entity/relation retrieval path.  Do not
                # index its serialized JSON as an ordinary document as well.
                if filename == 'medical_graph.json':
                    continue
                file_path = os.path.join(root, filename)
                if filename.endswith('.md'):
                    documents.extend(self.load_markdown(file_path))
                elif filename.endswith('.json'):
                    documents.extend(self.load_json(file_path))
        if self.logger:
            self.logger.info(f'Loaded {len(documents)} documents from {dir_path}')
        return documents


class TextChunker:
    def __init__(self, chunk_size: int = 500, chunk_overlap: int = 50, logger=None):
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.logger = logger

    def chunk_text(self, text: str) -> List[str]:
        paragraphs = text.split('\n\n')
        chunks = []
        current_chunk = ''
        for para in paragraphs:
            para = para.strip()
            if not para:
                continue
            if len(current_chunk) + len(para) <= self.chunk_size:
                current_chunk += '\n\n' + para if current_chunk else para
            else:
                if current_chunk:
                    chunks.append(current_chunk.strip())
                if len(para) > self.chunk_size:
                    chunks.extend(self._split_long_text(para))
                    current_chunk = ''
                else:
                    current_chunk = para
        if current_chunk:
            chunks.append(current_chunk.strip())
        return chunks

    def _split_long_text(self, text: str) -> List[str]:
        sentences = re.split(r'(?<=[。！？；\n])', text)
        chunks = []
        current_chunk = ''
        for sentence in sentences:
            sentence = sentence.strip()
            if not sentence:
                continue
            if len(current_chunk) + len(sentence) <= self.chunk_size:
                current_chunk += sentence
            else:
                if current_chunk:
                    chunks.append(current_chunk)
                current_chunk = sentence
        if current_chunk:
            chunks.append(current_chunk)
        return chunks

    def chunk_documents(self, documents: List[Dict]) -> List[Dict]:
        chunks = []
        for doc in documents:
            text_chunks = self.chunk_text(doc['content'])
            for i, chunk_text in enumerate(text_chunks):
                chunks.append({
                    'content': chunk_text,
                    'metadata': {
                        **doc['metadata'],
                        'chunk_index': i,
                        'total_chunks': len(text_chunks)
                    }
                })
        if self.logger:
            self.logger.info(f'Created {len(chunks)} chunks from {len(documents)} documents')
        return chunks


def _log_warn(logger, message: str):
    if hasattr(logger, 'warning'):
        logger.warning(message)
    elif hasattr(logger, 'warn'):
        logger.warn(message)
    else:
        logger.info(message)


def _is_graph_document(metadata: Dict) -> bool:
    source = str(metadata.get('source', '')).replace('\\', '/')
    return (str(metadata.get('filename', '')) == 'medical_graph'
            or source.rsplit('/', 1)[-1] == 'medical_graph.json')


def _tokenize_text(text: str) -> List[str]:
    stopwords = {
        '的', '了', '和', '与', '及', '是', '我', '你', '他', '她', '它',
        'this', 'that', 'for', 'with', 'from', 'have', 'has', 'your', 'and',
        'the', 'are', 'was', 'were', 'to', 'in', 'on', 'at'
    }

    lowered = text.lower()
    en_tokens = re.findall(r'[a-z0-9]{2,}', lowered)
    zh_spans = re.findall(r'[\u4e00-\u9fff]{2,}', text)
    zh_tokens: List[str] = []

    for span in zh_spans:
        if len(span) <= 4:
            zh_tokens.append(span)
        else:
            for i in range(len(span) - 1):
                zh_tokens.append(span[i:i + 2])

    all_tokens = en_tokens + zh_tokens
    return [token for token in all_tokens if token and token not in stopwords]


class HashEmbeddingEncoder:
    def __init__(self, dimension: int = 384):
        self.dimension = dimension

    def encode(self, texts: List[str]) -> List[List[float]]:
        vectors: List[List[float]] = []
        for text in texts:
            vector = [0.0] * self.dimension
            tokens = _tokenize_text(text)
            if not tokens:
                tokens = [text.strip() or 'empty']

            for token in tokens:
                digest = hashlib.sha1(token.encode('utf-8')).hexdigest()
                index = int(digest[:8], 16) % self.dimension
                sign = 1.0 if int(digest[8:16], 16) % 2 == 0 else -1.0
                vector[index] += sign

            norm = sum(value * value for value in vector) ** 0.5
            if norm > 0:
                vector = [value / norm for value in vector]
            vectors.append(vector)

        return vectors


class LexicalRetriever:
    def __init__(self, persist_path: str, logger=None):
        self.persist_path = persist_path
        self.logger = logger
        self.records: List[Dict] = []
        self._loaded = False

    def load(self):
        if self._loaded:
            return
        if os.path.exists(self.persist_path):
            try:
                with open(self.persist_path, 'r', encoding='utf-8') as f:
                    self.records = json.load(f)
            except Exception:
                self.records = []
        self._loaded = True

    def save(self):
        os.makedirs(os.path.dirname(self.persist_path), exist_ok=True)
        with open(self.persist_path, 'w', encoding='utf-8') as f:
            json.dump(self.records, f, ensure_ascii=False, indent=2)

    def _tokenize(self, text: str) -> List[str]:
        return _tokenize_text(text)

    def _score(self, query: str, query_tokens: List[str], doc: Dict) -> float:
        doc_tokens = doc.get('tokens', [])
        if not query_tokens or not doc_tokens:
            return 0.0

        q_counter = Counter(query_tokens)
        d_counter = Counter(doc_tokens)
        overlap = sum(min(q_counter[t], d_counter.get(t, 0)) for t in q_counter)
        base_score = overlap / (len(query_tokens) + 1)

        content = doc.get('content', '')
        if query and query in content:
            base_score += 0.3

        for token in set(query_tokens):
            if token and token in content:
                base_score += 0.03

        return base_score

    def build(self, chunks: List[Dict]) -> int:
        self.load()
        existing_ids = {r.get('id') for r in self.records}
        new_records = []

        for chunk in chunks:
            chunk_id = hashlib.md5(chunk['content'].encode('utf-8')).hexdigest()[:16]
            if chunk_id in existing_ids:
                continue
            new_records.append({
                'id': chunk_id,
                'content': chunk['content'],
                'metadata': chunk['metadata'],
                'tokens': self._tokenize(chunk['content'])
            })

        if new_records:
            self.records.extend(new_records)
            self.save()

        if self.logger:
            self.logger.info(
                f'Lexical index updated: +{len(new_records)} new chunks, total {len(self.records)} chunks'
            )
        return len(new_records)

    def search(self, query: str, top_k: int = 3) -> List[Dict]:
        self.load()
        if not self.records:
            return []

        query_tokens = self._tokenize(query)
        scored: List[Tuple[float, Dict]] = []

        for record in self.records:
            if _is_graph_document(record.get('metadata') or {}):
                continue
            score = self._score(query, query_tokens, record)
            if score > 0:
                scored.append((score, record))

        scored.sort(key=lambda x: x[0], reverse=True)
        results = []
        for score, record in scored[:top_k]:
            results.append({
                'content': record.get('content', ''),
                'metadata': record.get('metadata', {}),
                'distance': 1.0 / (score + 1e-6),
            })

        return results


class MilvusLiteRetriever:
    def __init__(self, persist_path: str, collection_name: str = 'medical_kb', dimension: int = 384, logger=None):
        self.persist_path = persist_path
        self.collection_name = collection_name
        self.dimension = dimension
        self.logger = logger
        self.db_path = os.path.join(self.persist_path, 'milvus_lite.db')
        self.manifest_path = os.path.join(self.persist_path, 'milvus_manifest.json')
        self._client = None
        self._encoder = HashEmbeddingEncoder(dimension=self.dimension)
        self._loaded = False
        self._known_ids = set()

    def load(self):
        if self._loaded:
            return

        os.makedirs(self.persist_path, exist_ok=True)

        try:
            from pymilvus import MilvusClient
        except Exception as exc:
            raise RuntimeError(f'pymilvus is not available: {exc}') from exc

        self._client = MilvusClient(
            self.db_path,
            grpc_options={
                "grpc.keepalive_time_ms": 60000,
                "grpc.keepalive_timeout_ms": 20000,
                "grpc.keepalive_permit_without_calls": 0,
            },
        )

        if os.path.exists(self.manifest_path):
            try:
                with open(self.manifest_path, 'r', encoding='utf-8') as f:
                    payload = json.load(f)
                self._known_ids = set(payload.get('ids', []))
            except Exception:
                self._known_ids = set()

        if not self._client.has_collection(collection_name=self.collection_name):
            self._client.create_collection(
                collection_name=self.collection_name,
                dimension=self.dimension,
                metric_type='COSINE',
            )
            if self.logger:
                self.logger.info(
                    f'Created Milvus Lite collection {self.collection_name} at {self.db_path}'
                )

        self._loaded = True

    def _save_manifest(self):
        with open(self.manifest_path, 'w', encoding='utf-8') as f:
            json.dump({'ids': sorted(self._known_ids)}, f, ensure_ascii=False, indent=2)

    def build(self, chunks: List[Dict]) -> int:
        self.load()

        new_records = []
        for chunk in chunks:
            chunk_id = int(hashlib.md5(chunk['content'].encode('utf-8')).hexdigest()[:15], 16)
            if chunk_id in self._known_ids:
                continue

            metadata = chunk.get('metadata', {})
            new_records.append({
                'id': chunk_id,
                'vector': self._encoder.encode([chunk['content']])[0],
                'content': chunk['content'],
                'source': metadata.get('source', ''),
                'category': metadata.get('category', ''),
                'filename': metadata.get('filename', ''),
                'chunk_index': int(metadata.get('chunk_index', 0)),
                'total_chunks': int(metadata.get('total_chunks', 0)),
            })

        if new_records:
            self._client.insert(collection_name=self.collection_name, data=new_records)
            for record in new_records:
                self._known_ids.add(record['id'])
            self._save_manifest()

        if self.logger:
            self.logger.info(
                f'Milvus Lite index updated: +{len(new_records)} new chunks, total {len(self._known_ids)} chunks'
            )

        return len(new_records)

    def _parse_hit(self, hit: Dict) -> Dict:
        entity = hit.get('entity', {}) if isinstance(hit, dict) else {}
        metadata = {
            'source': entity.get('source', ''),
            'category': entity.get('category', ''),
            'filename': entity.get('filename', ''),
            'chunk_index': entity.get('chunk_index', 0),
            'total_chunks': entity.get('total_chunks', 0),
        }
        return {
            'content': entity.get('content', ''),
            'metadata': metadata,
            'distance': hit.get('distance', 0.0) if isinstance(hit, dict) else 0.0,
        }

    def search(self, query: str, top_k: int = 3) -> List[Dict]:
        self.load()
        if not query.strip() or top_k <= 0 or not self._known_ids:
            return []

        query_vector = self._encoder.encode([query])[0]
        total = len(self._known_ids)
        limit = min(total, max(top_k * 10, 100))
        while True:
            # Milvus Lite releases differ in scalar string-filter support.
            # Filter in Python and expand the candidate window only if legacy
            # graph records crowd real documents out of the requested top_k.
            results = self._client.search(
                collection_name=self.collection_name,
                data=[query_vector],
                limit=limit,
                output_fields=['content', 'source', 'category', 'filename', 'chunk_index', 'total_chunks'],
            )
            hits = results[0] if results and isinstance(results, list) else []
            parsed_results = []
            for hit in hits:
                parsed = self._parse_hit(hit)
                if parsed['content'] and not _is_graph_document(parsed['metadata']):
                    parsed_results.append(parsed)
                    if len(parsed_results) >= top_k:
                        return parsed_results
            if limit >= total or len(hits) < limit:
                return parsed_results
            limit = min(total, limit * 2)


class KnowledgeBase:
    def __init__(self, kb_dir: str, persist_dir: str, embedding_model: str = 'BAAI/bge-small-zh-v1.5',
                 chunk_size: int = 500, chunk_overlap: int = 50, top_k: int = 3, logger=None,
                 backend: str = 'auto', milvus_collection_name: str = 'medical_kb',
                 vector_dimension: int = 384):
        self.kb_dir = kb_dir
        self.persist_dir = persist_dir
        self.embedding_model_name = embedding_model
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.top_k = top_k
        self.logger = logger
        self.backend = backend
        self.milvus_collection_name = milvus_collection_name
        self.vector_dimension = vector_dimension
        self._milvus_retriever = None
        self._lexical_retriever = LexicalRetriever(
            persist_path=os.path.join(self.persist_dir, 'lexical_index.json'),
            logger=self.logger,
        )
        self._knowledge_graph = None
        self._graph_derived_from_documents = False
        self._initialized = False
        self._last_search_results = []
        self._last_graph_results = []
        self._last_source_scores = {}
        self._last_score_query = None
        self._last_search_include_graph = None

    def init(self):
        if self._initialized:
            return

        os.makedirs(self.persist_dir, exist_ok=True)

        if self.backend in ('auto', 'milvus_lite'):
            try:
                self._milvus_retriever = MilvusLiteRetriever(
                    persist_path=self.persist_dir,
                    collection_name=self.milvus_collection_name,
                    dimension=self.vector_dimension,
                    logger=self.logger,
                )
                self._milvus_retriever.load()
                if self.logger:
                    self.logger.info(
                        f'RAG backend: milvus_lite ({self.milvus_collection_name})'
                    )
            except Exception as e:
                self._milvus_retriever = None
                if self.backend == 'milvus_lite':
                    raise
                if self.logger:
                    _log_warn(
                        self.logger,
                        f'Milvus Lite backend unavailable, fallback to lexical retrieval: {e}'
                    )

        self._lexical_retriever.load()
        self._init_knowledge_graph()
        self._initialized = True

    def _init_knowledge_graph(self):
        self._graph_derived_from_documents = False
        graph_path = os.path.join(self.kb_dir, 'medical_graph.json')
        if not os.path.isfile(graph_path):
            if self.logger:
                _log_warn(self.logger, f'Knowledge graph disabled: {graph_path} is missing')
            self._knowledge_graph = None
            return
        if os.path.isfile(os.path.join(os.path.dirname(self.kb_dir), 'metadata.yaml')):
            try:
                self._validate_active_graph_provenance(graph_path)
                self._graph_derived_from_documents = True
            except (OSError, ValueError, json.JSONDecodeError) as e:
                if self.logger:
                    _log_warn(self.logger, f'Knowledge graph disabled: {e}')
                self._knowledge_graph = None
                self._graph_derived_from_documents = False
                return
        try:
            from .knowledge_graph import MedicalKnowledgeGraph
            graph_dir = self.kb_dir
            self._knowledge_graph = MedicalKnowledgeGraph(
                data_dir=graph_dir, cache_dir=self.persist_dir, logger=self.logger)
            self._knowledge_graph.load()
            if self.logger:
                self.logger.info('Knowledge graph initialized')
        except Exception as e:
            if self.logger:
                _log_warn(self.logger, f'Failed to initialize knowledge graph: {e}')
            self._knowledge_graph = None
            self._graph_derived_from_documents = False

    def _validate_active_graph_provenance(self, graph_path):
        with open(graph_path, encoding='utf-8') as stream:
            graph = json.load(stream)
        if not isinstance(graph, dict) or graph.get('provenance_schema') != 1 or not graph.get('relations'):
            raise ValueError('active graph requires relation-level document provenance')
        root = Path(self.kb_dir).resolve()
        for relation in graph['relations']:
            source = relation.get('source_document')
            quote = relation.get('evidence_quote')
            digest = relation.get('source_sha256')
            if not isinstance(source, str) or not source or not isinstance(quote, str) or not quote:
                raise ValueError('graph relation lacks a source document or evidence quote')
            path = (root / source).resolve()
            if root not in path.parents or path.name == 'medical_graph.json':
                raise ValueError('graph source path escapes active documents')
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != digest:
                raise ValueError(f'graph source hash mismatch: {source}')
            if quote not in content.decode('utf-8'):
                raise ValueError(f'graph evidence absent from source: {source}')

    def build(self):
        if not self._initialized:
            self.init()
        loader = DocumentLoader(logger=self.logger)
        chunker = TextChunker(chunk_size=self.chunk_size, chunk_overlap=self.chunk_overlap, logger=self.logger)
        documents = loader.load_directory(self.kb_dir)
        if not documents:
            if self.logger:
                _log_warn(self.logger, 'No documents found in knowledge base directory')
            return

        chunks = chunker.chunk_documents(documents)
        if not chunks:
            return

        lexical_added = self._lexical_retriever.build(chunks)

        milvus_added = 0
        if self._milvus_retriever is not None:
            milvus_added = self._milvus_retriever.build(chunks)

        if self.logger:
            if self._milvus_retriever is not None:
                self.logger.info(
                    f'KB build completed: lexical +{lexical_added}, milvus_lite +{milvus_added}'
                )
            else:
                self.logger.info(
                    f'KB build completed: lexical +{lexical_added}, total {len(self._lexical_retriever.records)}'
                )

    def search(self, query: str, top_k: int = None, include_graph: bool = True) -> List[Dict]:
        if not self._initialized:
            self.init()

        if top_k is None:
            top_k = self.top_k

        milvus_results = []
        lexical_results = []
        graph_results = []

        if self._milvus_retriever is not None:
            try:
                milvus_results = self._milvus_retriever.search(query=query, top_k=top_k)
                for r in milvus_results:
                    r['retrieval_source'] = 'milvus'
            except Exception as e:
                if self.logger:
                    _log_warn(self.logger, f'Milvus Lite search failed: {e}')

        lexical_results = self._lexical_retriever.search(query=query, top_k=top_k)
        for r in lexical_results:
            r['retrieval_source'] = 'lexical'

        if include_graph and self._knowledge_graph is not None:
            try:
                graph_entities = self._knowledge_graph._extract_entities(query)
                for entity in graph_entities:
                    entity_info = self._knowledge_graph._get_entity(entity['id']) or {}
                    graph_results.append({
                        'content': f"{entity['type']}: {entity['name']}\n{entity_info.get('description', '')}",
                        'metadata': {
                            'category': entity['type'],
                            'filename': 'knowledge_graph',
                            'entity_id': entity['id']
                        },
                        'distance': 0.0,
                        'retrieval_source': 'graph'
                    })
            except Exception as e:
                if self.logger:
                    _log_warn(self.logger, f'Knowledge graph search failed: {e}')

        fused_results = self._fuse_with_rrf(milvus_results, lexical_results, graph_results, top_k)
        self._last_source_scores = {
            'milvus': max((max(0.0, min(1.0, float(r.get('distance', 0.0))))
                           for r in milvus_results), default=0.0),
            'lexical': max((max(0.0, min(1.0, 1.0 / (float(r.get('distance', 0.0)) + 1.0)))
                            for r in lexical_results), default=0.0),
        }
        self._last_score_query = query
        self._last_search_include_graph = include_graph
        self._last_search_results = fused_results
        self._last_graph_results = graph_results

        if self.logger:
            self.logger.info(f'Retrieved {len(fused_results)} documents (Milvus:{len(milvus_results)}, Lexical:{len(lexical_results)}, Graph:{len(graph_results)}) for query: {query[:50]}...')
        return fused_results

    def _fuse_with_rrf(self, milvus_results: List[Dict], lexical_results: List[Dict], 
                      graph_results: List[Dict], top_k: int) -> List[Dict]:
        rrf_k = 60.0
        
        doc_scores = {}
        
        for rank, result in enumerate(milvus_results, start=1):
            key = result.get('content', '')[:200]
            if key not in doc_scores:
                doc_scores[key] = {'score': 0.0, 'result': result, 'sources': [], 'source_scores': {}}
            doc_scores[key]['score'] += 1.0 / (rrf_k + rank)
            doc_scores[key]['sources'].append('milvus')
            doc_scores[key]['source_scores']['milvus'] = max(
                0.0, min(1.0, float(result.get('distance', 0.0))))

        for rank, result in enumerate(lexical_results, start=1):
            key = result.get('content', '')[:200]
            if key not in doc_scores:
                doc_scores[key] = {'score': 0.0, 'result': result, 'sources': [], 'source_scores': {}}
            doc_scores[key]['score'] += 1.0 / (rrf_k + rank) * 0.8
            doc_scores[key]['sources'].append('lexical')
            doc_scores[key]['source_scores']['lexical'] = max(
                0.0, 1.0 / (float(result.get('distance', 0.0)) + 1.0))

        for rank, result in enumerate(graph_results, start=1):
            key = result.get('content', '')[:200]
            if key not in doc_scores:
                doc_scores[key] = {'score': 0.0, 'result': result, 'sources': [], 'source_scores': {}}
            doc_scores[key]['score'] += 1.0 / (rrf_k + rank) * 1.2
            doc_scores[key]['sources'].append('graph')

        for key in doc_scores:
            item = doc_scores[key]
            item['score'] *= 1.1 if len(item['sources']) >= 2 else 1.0
            item['result'] = dict(item['result'],
                                  fusion_score=item['score'],
                                  fusion_sources=list(dict.fromkeys(item['sources'])),
                                  source_scores=dict(item['source_scores']))

        fused = sorted(doc_scores.values(), key=lambda x: x['score'], reverse=True)
        return [item['result'] for item in fused[:top_k]]

    def get_context_string(self, query: str, top_k: int = None, include_graph: bool = True) -> str:
        results = self.search(query, top_k, include_graph=include_graph)
        context_parts = []
        if results:
            for i, r in enumerate(results):
                category = r['metadata'].get('category', 'unknown')
                source = r['metadata'].get('filename', 'unknown')
                retrieval_source = r.get('retrieval_source', 'unknown')
                score_info = f"(score:{r.get('fusion_score', 0):.4f})" if r.get('fusion_score') else ""
                context_parts.append(f'[{i+1}] [{category}/{source}/{retrieval_source}] {score_info}\n{r["content"]}')
        
        graph_context = self._get_graph_context(query) if include_graph else ''
        if graph_context:
            context_parts.append(f'[知识图谱扩展]\n{graph_context}')
        
        return '\n\n---\n\n'.join(context_parts)

    def _get_graph_context(self, query: str) -> str:
        if self._knowledge_graph is None:
            return ''
        try:
            graph_result = self._knowledge_graph.search(query)
            if graph_result:
                self._last_graph_results = self._knowledge_graph._extract_entities(query)
                return graph_result
        except Exception as e:
            if self.logger:
                _log_warn(self.logger, f'Knowledge graph search failed: {e}')
        return ''

    def calculate_confidence(self, query: str, include_graph: bool = True) -> Dict:
        if not self._initialized:
            self.init()

        if (self._last_score_query is not None and
                (self._last_score_query != query or
                 self._last_search_include_graph != include_graph)):
            self.search(query, include_graph=include_graph)
        elif self._last_score_query is None and not self._last_search_results:
            self.search(query, include_graph=include_graph)
        search_results = self._last_search_results
        graph_entities = self._last_graph_results or []

        vector_scores = []
        lexical_scores = []
        graph_score = 0.0
        total_score = 0.0

        if search_results:
            for r in search_results:
                scores = r.get('source_scores') or {}
                if 'milvus' in scores:
                    vector_scores.append(float(scores['milvus']))
                elif r.get('retrieval_source') == 'milvus':
                    vector_scores.append(float(r.get('distance', 0.0)))
                if 'lexical' in scores:
                    lexical_scores.append(float(scores['lexical']))
                elif r.get('retrieval_source') == 'lexical':
                    lexical_scores.append(1.0 / (float(r.get('distance', 0.0)) + 1.0))

        if self._last_score_query == query:
            vector_scores.append(self._last_source_scores.get('milvus', 0.0))
            lexical_scores.append(self._last_source_scores.get('lexical', 0.0))
        vector_score = max((max(0.0, min(1.0, score)) for score in vector_scores), default=0.0)
        lexical_score = max((max(0.0, min(1.0, score)) for score in lexical_scores), default=0.0)

        if graph_entities and not self._graph_derived_from_documents:
            graph_score = min(1.0, len(graph_entities) / 5.0)

        has_vector = vector_score > 0.0
        has_lexical = lexical_score > 0.0
        has_graph = graph_score > 0.0
        active_sources = sum([has_vector, has_lexical, has_graph])

        if active_sources == 0:
            total_score = 0.0
        elif active_sources == 1:
            if has_vector:
                total_score = vector_score
            elif has_graph:
                total_score = graph_score * 0.8 + 0.2
            else:
                total_score = lexical_score * 0.7 + 0.1
        elif active_sources == 2:
            if has_vector and has_graph:
                total_score = 0.5 * vector_score + 0.5 * graph_score
            elif has_vector and has_lexical:
                total_score = 0.55 * vector_score + 0.45 * lexical_score
            else:
                total_score = 0.4 * lexical_score + 0.6 * graph_score
        else:
            total_score = 0.4 * vector_score + 0.3 * lexical_score + 0.3 * graph_score

        if total_score >= 0.7:
            confidence_level = 'high'
        elif total_score >= 0.4:
            confidence_level = 'medium'
        else:
            confidence_level = 'low'

        return {
            'confidence': confidence_level,
            'confidence_score': round(total_score, 4),
            'vector_score': round(vector_score, 4),
            'lexical_score': round(lexical_score, 4),
            'graph_score': round(graph_score, 4),
            'matched_entities': len(graph_entities),
            'retrieved_docs': len(search_results),
            'active_sources': active_sources
        }

    def get_sources(self, query: str, include_graph: bool = True) -> List[Dict]:
        if not self._initialized:
            self.init()

        if (self._last_score_query is not None and
                (self._last_score_query != query or
                 self._last_search_include_graph != include_graph)):
            self.search(query, include_graph=include_graph)
        elif self._last_score_query is None and not self._last_search_results:
            self.search(query, include_graph=include_graph)
        search_results = self._last_search_results
        graph_entities = self._last_graph_results or []

        sources = []

        for i, r in enumerate(search_results):
            category = r['metadata'].get('category', 'unknown')
            filename = r['metadata'].get('filename', 'unknown')
            retrieval_source = r.get('retrieval_source', 'lexical')
            
            if retrieval_source == 'milvus':
                source_type = 'vector'
            elif retrieval_source == 'graph':
                source_type = 'graph'
            else:
                source_type = 'document'
            
            sources.append({
                'type': source_type,
                'content': r['content'][:150] + '...' if len(r['content']) > 150 else r['content'],
                'category': category,
                'filename': filename,
                'distance': round(r.get('distance', 0.0), 4),
                'fusion_score': round(r.get('fusion_score', 0.0), 4),
                'index': i + 1
            })

        return sources

    def write_metadata(self, version: str, embedding_model: str = "HashEmbeddingEncoder",
                       embedding_dimension: int = 384, extra: dict = None) -> str:
        """Write metadata.yaml to the KB directory. Returns the file path."""
        metadata = {
            "version": version,
            "embedding_model": embedding_model,
            "embedding_dimension": embedding_dimension,
            "chunk_size": self.chunk_size,
            "chunk_overlap": self.chunk_overlap,
            "created_at": datetime.now().isoformat(),
        }
        if extra:
            metadata.update(extra)

        kb_root = os.path.dirname(self.kb_dir) if os.path.basename(self.kb_dir) == "documents" else self.kb_dir
        metadata_path = os.path.join(kb_root, "metadata.yaml")
        os.makedirs(kb_root, exist_ok=True)
        with open(metadata_path, "w", encoding="utf-8") as f:
            yaml.dump(metadata, f, allow_unicode=True, default_flow_style=False)
        return metadata_path

    @staticmethod
    def read_metadata(kb_root: str) -> Optional[dict]:
        """Read metadata.yaml from a KB root directory."""
        metadata_path = os.path.join(kb_root, "metadata.yaml")
        if not os.path.exists(metadata_path):
            return None
        with open(metadata_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)

    @staticmethod
    def validate_package(kb_root: str, expected_dimension: int = 384) -> Tuple[bool, str]:
        """Validate a KB package directory. Returns (ok, reason)."""
        metadata = KnowledgeBase.read_metadata(kb_root)
        if metadata is None:
            return False, "metadata.yaml not found"

        for field in ("version", "embedding_model", "embedding_dimension"):
            if field not in metadata:
                return False, f"metadata.yaml missing: {field}"

        dim = metadata.get("embedding_dimension")
        if dim != expected_dimension:
            return False, f"Dimension mismatch: expected {expected_dimension}, got {dim}"

        index_dir = os.path.join(kb_root, "index")
        if os.path.isdir(index_dir):
            db_file = os.path.join(index_dir, "milvus_lite.db")
            if os.path.exists(db_file):
                try:
                    from pymilvus import MilvusClient
                    client = MilvusClient(
                        db_file,
                        grpc_options={
                            "grpc.keepalive_time_ms": 60000,
                            "grpc.keepalive_timeout_ms": 20000,
                            "grpc.http2.max_pings_without_data": 0,
                        },
                    )
                    if not client.list_collections():
                        return False, "Milvus index has no collections"
                except Exception as e:
                    return False, f"Failed to load Milvus index: {e}"

        return True, "ok"
