import json
import os
import re
import sqlite3
import threading
from collections import OrderedDict
from typing import List, Dict, Set, Optional


class MedicalKnowledgeGraph:
    def __init__(self, data_dir: str, logger=None, cache_size: int = 100,
                 cache_dir: Optional[str] = None):
        self.data_dir = data_dir
        self.cache_dir = cache_dir or data_dir
        self.logger = logger
        self.cache_size = cache_size
        self._db_path = None
        self._conn = None
        self._conn_lock = threading.Lock()
        self._entities_cache = OrderedDict()
        self._relations_cache = OrderedDict()
        self._index_cache = {}
        self._loaded = False
        self._relation_weights = {
            '症状': 1.0,
            'has_symptom': 1.0,
            '常用药物': 0.9,
            '治疗药物': 0.9,
            'treated_by': 0.9,
            '并发症': 0.8,
            'complication': 0.8,
            '相关疾病': 0.6,
            'related_to': 0.6,
            '副作用': 0.7,
            '禁忌症': 0.85,
            '适应症': 0.9,
            '属于': 0.5,
            'is_a': 0.5,
            '中药': 0.75,
            '中成药': 0.7,
        }
        self._medical_synonyms = {
            '高血压': ['高血压病', '血压高', '血压升高', '原发性高血压'],
            '糖尿病': ['消渴病', '血糖高', '高血糖'],
            '冠心病': ['冠状动脉粥样硬化性心脏病', '冠脉病变'],
            '脑卒中': ['中风', '脑血管意外', '脑梗死'],
            '感冒': ['伤风', '上呼吸道感染'],
            '咳嗽': ['干咳', '咳嗽不止'],
            '发热': ['发烧', '体温升高'],
            '头痛': ['头疼'],
            '头晕': ['眩晕'],
            '心悸': ['心慌'],
            '胸闷': ['胸部不适'],
            '呼吸困难': ['喘不上气', '气短'],
            '失眠': ['睡不着', '睡眠障碍'],
            '乏力': ['疲劳', '疲倦'],
            '恶心': ['反胃'],
            '呕吐': ['呕逆'],
            '腹痛': ['肚子痛'],
            '腹泻': ['拉肚子', '泄泻'],
            '便秘': ['大便不通'],
            '水肿': ['浮肿'],
            '血尿': ['尿中带血'],
            '蛋白尿': ['尿蛋白'],
            '贫血': ['血虚'],
            '关节炎': ['关节痛'],
            '腰痛': ['腰酸'],
            '耳鸣': ['耳朵响'],
            '视力模糊': ['视物不清'],
            '麻木': ['发麻'],
            '抽搐': ['抽筋'],
            '抑郁': ['忧郁'],
            '焦虑': ['忧虑'],
        }
        self._symptom_abbreviations = {
            'BP': ['血压', 'blood pressure'],
            'HR': ['心率', 'heart rate'],
            'RR': ['呼吸频率', 'respiratory rate'],
            'SPO2': ['血氧饱和度', '氧饱和度'],
            'BMI': ['身体质量指数', '体重指数'],
            'T': ['体温', 'temperature'],
            'WBC': ['白细胞', '白血球'],
            'RBC': ['红细胞', '红血球'],
            'Hb': ['血红蛋白', '血色素'],
            'PLT': ['血小板'],
            'ALT': ['谷丙转氨酶'],
            'AST': ['谷草转氨酶'],
            'BUN': ['尿素氮'],
            'Cr': ['肌酐'],
            'GLU': ['血糖', '葡萄糖'],
            'TC': ['总胆固醇'],
            'TG': ['甘油三酯'],
            'HDL': ['高密度脂蛋白'],
            'LDL': ['低密度脂蛋白'],
        }

    def load(self):
        if self._loaded:
            return
        # A graph object can be reloaded after an OTA switch.  Its SQLite
        # tables are rebuilt below, so no object-level cache may survive the
        # previous graph version.
        self._entities_cache.clear()
        self._relations_cache.clear()
        self._index_cache = {}
        os.makedirs(self.cache_dir, exist_ok=True)
        self._db_path = os.path.join(self.cache_dir, 'kg_cache.sqlite')
        self._init_database()
        self._build_db_from_json()
        self._build_index_cache()
        self._loaded = True
        if self.logger:
            self.logger.info(f'Knowledge graph loaded with SQLite backend: {self._db_path}')

    def close(self):
        with self._conn_lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
            self._loaded = False

    def _init_database(self):
        with self._conn_lock:
            self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
            cursor = self._conn.cursor()
            
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS entities (
                    id TEXT PRIMARY KEY,
                    name TEXT,
                    type TEXT,
                    aliases TEXT,
                    description TEXT,
                    properties TEXT
                )
            ''')
            
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS relations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT,
                    target TEXT,
                    type TEXT
                )
            ''')
            
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS inverted_index (
                    token TEXT,
                    entity_id TEXT,
                    PRIMARY KEY (token, entity_id)
                )
            ''')
            
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS name_index (
                    name TEXT,
                    entity_id TEXT,
                    type TEXT,
                    PRIMARY KEY (name, entity_id)
                )
            ''')
            
            self._conn.commit()

    def _build_db_from_json(self):
        with self._conn_lock:
            cursor = self._conn.cursor()
            cursor.execute('DELETE FROM entities')
            cursor.execute('DELETE FROM relations')
            cursor.execute('DELETE FROM inverted_index')
            cursor.execute('DELETE FROM name_index')
            
            for filename in os.listdir(self.data_dir):
                if filename.endswith('.json'):
                    file_path = os.path.join(self.data_dir, filename)
                    self._load_json_to_db(file_path)
            
            self._conn.commit()

    def _load_json_to_db(self, file_path: str):
        with open(file_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        cursor = self._conn.cursor()
        
        if isinstance(data, dict) and 'entities' in data:
            for entity_id, entity in data['entities'].items():
                aliases = json.dumps(entity.get('aliases', []), ensure_ascii=False)
                properties = json.dumps({k: v for k, v in entity.items() 
                                      if k not in ['id', 'name', 'type', 'aliases', 'description']}, 
                                      ensure_ascii=False)
                cursor.execute('''
                    INSERT OR REPLACE INTO entities 
                    (id, name, type, aliases, description, properties)
                    VALUES (?, ?, ?, ?, ?, ?)
                ''', (entity_id, entity.get('name', ''), entity.get('type', ''), 
                      aliases, entity.get('description', ''), properties))
                
                name = entity.get('name', '').lower()
                cursor.execute('INSERT OR REPLACE INTO name_index (name, entity_id, type) VALUES (?, ?, ?)',
                              (name, entity_id, entity.get('type', '')))
                for alias in entity.get('aliases', []):
                    cursor.execute('INSERT OR REPLACE INTO name_index (name, entity_id, type) VALUES (?, ?, ?)',
                                  (alias.lower(), entity_id, entity.get('type', '')))
                
                tokens = self._tokenize(name)
                for token in tokens:
                    cursor.execute('INSERT OR REPLACE INTO inverted_index (token, entity_id) VALUES (?, ?)',
                                  (token, entity_id))
        
        if isinstance(data, dict) and 'relations' in data:
            for rel in data['relations']:
                cursor.execute('INSERT INTO relations (source, target, type) VALUES (?, ?, ?)',
                              (rel.get('source', ''), rel.get('target', ''), rel.get('type', '')))

    def _build_index_cache(self):
        self._index_cache = {'disease': {}, 'symptom': {}, 'drug': {}}
        with self._conn_lock:
            cursor = self._conn.cursor()
            for entity_type in ['disease', 'symptom', 'drug']:
                cursor.execute('SELECT name, entity_id FROM name_index WHERE type = ?', (entity_type,))
                for row in cursor.fetchall():
                    self._index_cache[entity_type][row[0]] = row[1]

    def _get_entity(self, entity_id: str) -> Dict:
        if entity_id in self._entities_cache:
            self._entities_cache.move_to_end(entity_id)
            return self._entities_cache[entity_id]
        
        with self._conn_lock:
            cursor = self._conn.cursor()
            cursor.execute('SELECT * FROM entities WHERE id = ?', (entity_id,))
            row = cursor.fetchone()
            if row:
                entity = {
                    'id': row[0],
                    'name': row[1],
                    'type': row[2],
                    'aliases': json.loads(row[3]) if row[3] else [],
                    'description': row[4]
                }
                entity.update(json.loads(row[5]) if row[5] else {})
                
                self._entities_cache[entity_id] = entity
                if len(self._entities_cache) > self.cache_size:
                    self._entities_cache.popitem(last=False)
                
                return entity
        
        return {}

    def _get_relations_by_source(self, source_id: str) -> List[Dict]:
        key = f'source_{source_id}'
        if key in self._relations_cache:
            self._relations_cache.move_to_end(key)
            return self._relations_cache[key]
        
        with self._conn_lock:
            cursor = self._conn.cursor()
            cursor.execute('SELECT source, target, type FROM relations WHERE source = ?', (source_id,))
            relations = []
            for row in cursor.fetchall():
                relations.append({'source': row[0], 'target': row[1], 'type': row[2]})
            
            self._relations_cache[key] = relations
            if len(self._relations_cache) > self.cache_size:
                self._relations_cache.popitem(last=False)
            
            return relations

    def _get_relations_by_target(self, target_id: str) -> List[Dict]:
        key = f'target_{target_id}'
        if key in self._relations_cache:
            self._relations_cache.move_to_end(key)
            return self._relations_cache[key]
        
        with self._conn_lock:
            cursor = self._conn.cursor()
            cursor.execute('SELECT source, target, type FROM relations WHERE target = ?', (target_id,))
            relations = []
            for row in cursor.fetchall():
                relations.append({'source': row[0], 'target': row[1], 'type': row[2]})
            
            self._relations_cache[key] = relations
            if len(self._relations_cache) > self.cache_size:
                self._relations_cache.popitem(last=False)
            
            return relations

    def _search_by_token(self, token: str) -> List[str]:
        with self._conn_lock:
            cursor = self._conn.cursor()
            cursor.execute('SELECT entity_id FROM inverted_index WHERE token = ?', (token,))
            return [row[0] for row in cursor.fetchall()]

    def _find_entity_by_name(self, name: str) -> Optional[str]:
        name_lower = name.lower()
        for entity_type in ['disease', 'symptom', 'drug']:
            if name_lower in self._index_cache[entity_type]:
                return self._index_cache[entity_type][name_lower]
        return None

    def _tokenize(self, text: str) -> List[str]:
        text = re.sub(r'[^\w\u4e00-\u9fff]', ' ', text)
        tokens = text.split()
        result = []
        for token in tokens:
            result.append(token)
            if len(token) > 2:
                for i in range(len(token) - 1):
                    result.append(token[i:i+2])
        return list(set(result))

    def _expand_synonyms(self, query: str) -> str:
        expanded_query = query
        for term, synonyms in self._medical_synonyms.items():
            for synonym in synonyms:
                if synonym in expanded_query:
                    expanded_query = expanded_query.replace(synonym, term)
        
        for abbr, full_forms in self._symptom_abbreviations.items():
            if abbr in expanded_query:
                for full_form in full_forms:
                    if full_form not in expanded_query:
                        expanded_query += ' ' + full_form
            else:
                for full_form in full_forms:
                    if full_form in expanded_query:
                        expanded_query += ' ' + abbr
        
        return expanded_query

    def _extract_entities(self, query: str) -> List[Dict]:
        expanded_query = self._expand_synonyms(query)
        query_lower = expanded_query.lower()
        matched = []
        visited = set()

        for token in self._tokenize(query_lower):
            entity_ids = self._search_by_token(token)
            for entity_id in entity_ids:
                if entity_id in visited:
                    continue
                visited.add(entity_id)
                entity = self._get_entity(entity_id)
                name = entity.get('name', '').lower()
                if name in query_lower or name in query.lower():
                    matched.append({
                        'id': entity_id,
                        'name': entity.get('name', ''),
                        'type': entity.get('type', '')
                    })

        for name, entity_id in self._index_cache.get('disease', {}).items():
            if entity_id in visited:
                continue
            if name in query_lower or name in query.lower():
                visited.add(entity_id)
                entity = self._get_entity(entity_id)
                matched.append({
                    'id': entity_id,
                    'name': entity.get('name', ''),
                    'type': 'disease'
                })

        for name, entity_id in self._index_cache.get('symptom', {}).items():
            if entity_id in visited:
                continue
            if name in query_lower or name in query.lower():
                visited.add(entity_id)
                entity = self._get_entity(entity_id)
                matched.append({
                    'id': entity_id,
                    'name': entity.get('name', ''),
                    'type': 'symptom'
                })

        for name, entity_id in self._index_cache.get('drug', {}).items():
            if entity_id in visited:
                continue
            if name in query_lower or name in query.lower():
                visited.add(entity_id)
                entity = self._get_entity(entity_id)
                matched.append({
                    'id': entity_id,
                    'name': entity.get('name', ''),
                    'type': 'drug'
                })

        return matched

    def multi_hop_query(self, start_entity_name: str, max_hops: int = 2) -> List[Dict]:
        expanded_name = self._expand_synonyms(start_entity_name)
        start_entity_name_lower = expanded_name.lower()
        
        matched_entities = self._extract_entities(start_entity_name)
        if matched_entities:
            start_entity_name = matched_entities[0]['name']
            start_entity_name_lower = start_entity_name.lower()
        
        entity_id = self._find_entity_by_name(start_entity_name_lower)

        if not entity_id:
            return []

        visited = {entity_id}
        results = []
        current_level = [(entity_id, 0, [], 1.0)]

        while current_level:
            curr_id, hop_count, path, accumulated_weight = current_level.pop(0)
            if hop_count >= max_hops:
                continue

            relations = self._get_relations_by_source(curr_id)
            if relations:
                scored_relations = {}
                for rel in relations:
                    rel_type = rel.get('type', '')
                    target_id = rel.get('target', '')
                    if rel_type not in scored_relations:
                        scored_relations[rel_type] = []
                    scored_relations[rel_type].append(target_id)
                
                sorted_relations = []
                for rel_type, targets in scored_relations.items():
                    weight = self._relation_weights.get(rel_type, 0.5)
                    sorted_relations.append((rel_type, targets, weight))
                sorted_relations.sort(key=lambda x: x[2], reverse=True)
                
                for rel_type, targets, weight in sorted_relations:
                    new_weight = accumulated_weight * weight
                    
                    for target_id in targets:
                        if target_id in visited:
                            continue
                        visited.add(target_id)
                        target_entity = self._get_entity(target_id)
                        curr_entity = self._get_entity(curr_id)
                        new_path = path + [{
                            'source': curr_entity.get('name', ''),
                            'relation': rel_type,
                            'target': target_entity.get('name', ''),
                            'target_type': target_entity.get('type', ''),
                            'weight': weight
                        }]

                        if hop_count + 1 == max_hops:
                            results.append({
                                'path': new_path,
                                'final_entity': target_entity,
                                'path_weight': new_weight
                            })
                        else:
                            current_level.append((target_id, hop_count + 1, new_path, new_weight))

        results = self._deduplicate_paths(results)
        results = self._detect_conflicts(results)
        results.sort(key=lambda x: x.get('path_weight', 0.0), reverse=True)
        return results

    def _deduplicate_paths(self, results: List[Dict]) -> List[Dict]:
        final_entity_map = {}
        for result in results:
            final_entity_id = result['final_entity'].get('id', '')
            final_entity_name = result['final_entity'].get('name', '')
            key = f"{final_entity_id}_{final_entity_name}"
            
            if key not in final_entity_map:
                final_entity_map[key] = result
            else:
                existing_weight = final_entity_map[key].get('path_weight', 0.0)
                new_weight = result.get('path_weight', 0.0)
                if new_weight > existing_weight:
                    final_entity_map[key] = result
        
        return list(final_entity_map.values())

    def _detect_conflicts(self, results: List[Dict]) -> List[Dict]:
        drug_conflicts = {}
        
        for result in results:
            for step in result['path']:
                if step.get('relation') in ['常用药物', '治疗药物', 'treated_by']:
                    drug_name = step.get('target', '')
                    if drug_name not in drug_conflicts:
                        drug_conflicts[drug_name] = {'uses': [], 'contraindications': []}
                    drug_conflicts[drug_name]['uses'].append(step.get('source', ''))
                
                if step.get('relation') in ['禁忌症', '副作用']:
                    drug_name = step.get('target', '')
                    if drug_name not in drug_conflicts:
                        drug_conflicts[drug_name] = {'uses': [], 'contraindications': []}
                    drug_conflicts[drug_name]['contraindications'].append(step.get('source', ''))

        for result in results:
            conflicts = []
            for step in result['path']:
                drug_name = step.get('target', '')
                if drug_name in drug_conflicts:
                    info = drug_conflicts[drug_name]
                    if info['uses'] and info['contraindications']:
                        conflicts.append({
                            'drug': drug_name,
                            'used_for': info['uses'],
                            'contraindicated_for': info['contraindications'],
                            'message': f"药物'{drug_name}'存在使用冲突：用于{','.join(info['uses'])}，但禁用于{','.join(info['contraindications'])}"
                        })
            
            if conflicts:
                result['conflicts'] = conflicts

        return results

    def query_disease_by_symptom(self, symptom_name: str) -> List[Dict]:
        symptom_name_lower = symptom_name.lower()
        symptom_id = self._find_entity_by_name(symptom_name_lower)
        if not symptom_id:
            return []
        diseases = []
        relations = self._get_relations_by_target(symptom_id)
        for rel in relations:
            if rel.get('type') in ['has_symptom', '症状']:
                disease_id = rel.get('source')
                disease = self._get_entity(disease_id)
                if disease:
                    diseases.append(disease)
        return diseases

    def query_symptoms_of_disease(self, disease_name: str) -> List[Dict]:
        disease_name_lower = disease_name.lower()
        disease_id = self._find_entity_by_name(disease_name_lower)
        if not disease_id:
            return []
        symptoms = []
        relations = self._get_relations_by_source(disease_id)
        for rel in relations:
            if rel.get('type') in ['has_symptom', '症状']:
                symptom_id = rel.get('target')
                symptom = self._get_entity(symptom_id)
                if symptom:
                    symptoms.append(symptom)
        return symptoms

    def query_drugs_for_disease(self, disease_name: str) -> List[Dict]:
        disease_name_lower = disease_name.lower()
        disease_id = self._find_entity_by_name(disease_name_lower)
        if not disease_id:
            return []
        drugs = []
        relations = self._get_relations_by_source(disease_id)
        for rel in relations:
            if rel.get('type') in ['treated_by', '治疗药物', '常用药物']:
                drug_id = rel.get('target')
                drug = self._get_entity(drug_id)
                if drug:
                    drugs.append(drug)
        return drugs

    def query_disease_for_drug(self, drug_name: str) -> List[Dict]:
        drug_name_lower = drug_name.lower()
        drug_id = self._find_entity_by_name(drug_name_lower)
        if not drug_id:
            return []
        diseases = []
        relations = self._get_relations_by_target(drug_id)
        for rel in relations:
            if rel.get('type') in ['treated_by', '治疗药物', '常用药物']:
                disease_id = rel.get('source')
                disease = self._get_entity(disease_id)
                if disease:
                    diseases.append(disease)
        return diseases

    def query_related_entities(self, entity_name: str) -> Dict:
        entity_name_lower = entity_name.lower()
        entity_id = self._find_entity_by_name(entity_name_lower)
        if not entity_id:
            return {}
        
        entity = self._get_entity(entity_id)
        entity_type = entity.get('type', '')
        
        result = {'entity': entity, 'type': entity_type, 'relations': []}
        
        out_relations = self._get_relations_by_source(entity_id)
        for rel in out_relations:
            target = self._get_entity(rel.get('target', ''))
            result['relations'].append({
                'type': rel.get('type', ''),
                'target': target.get('name', ''),
                'target_type': target.get('type', '')
            })
        
        in_relations = self._get_relations_by_target(entity_id)
        for rel in in_relations:
            source = self._get_entity(rel.get('source', ''))
            result['relations'].append({
                'type': rel.get('type', ''),
                'source': source.get('name', ''),
                'source_type': source.get('type', '')
            })
        
        return result

    def search(self, query: str) -> str:
        query_lower = query.lower()
        results = []
        matched_entities = self._extract_entities(query)

        if matched_entities:
            for entity_info in matched_entities:
                entity_id = entity_info['id']
                entity = self._get_entity(entity_id)
                entity_type = entity_info['type']

                if entity_type == 'disease':
                    symptoms = self.query_symptoms_of_disease(entity.get('name', ''))
                    drugs = self.query_drugs_for_disease(entity.get('name', ''))
                    complications = []
                    cited_documents = []
                    
                    rels = self._get_relations_by_source(entity_id)
                    for rel in rels:
                        if rel.get('type') in ['并发症', 'complication']:
                            comp_id = rel.get('target')
                            comp_entity = self._get_entity(comp_id)
                            if comp_entity:
                                complications.append(comp_entity.get('name', ''))
                        elif rel.get('type') == '文档提及':
                            document = self._get_entity(rel.get('target', ''))
                            if document.get('source_document'):
                                cited_documents.append(document)

                    multi_hop_results = self.multi_hop_query(entity.get('name', ''), max_hops=2)

                    result_text = f"疾病: {entity.get('name', '')}\n"
                    if entity.get('description'):
                        result_text += f"描述: {entity['description']}\n"
                    if symptoms:
                        symptom_names = [s.get('name', '') for s in symptoms]
                        result_text += f"常见症状: {', '.join(symptom_names)}\n"
                    if drugs:
                        drug_names = [dg.get('name', '') for dg in drugs]
                        result_text += f"常用药物: {', '.join(drug_names)}\n"
                    if complications:
                        result_text += f"并发症: {', '.join(complications)}\n"
                    for document in cited_documents[:3]:
                        result_text += f"来源文档: {document['source_document']}\n"
                        result_text += f"{document.get('description', '')}\n"

                    if multi_hop_results:
                        result_text += "关联知识:\n"
                        for hop in multi_hop_results[:3]:
                            path_str = " → ".join([f"{p['source']}({p['relation']})" for p in hop['path']])
                            path_str += f" → {hop['final_entity'].get('name', '')}"
                            weight = hop.get('path_weight', 0.0)
                            result_text += f"  - {path_str} (权重:{weight:.2f})\n"
                            
                            if hop.get('conflicts'):
                                result_text += "    ⚠️ 冲突提示:\n"
                                for conflict in hop['conflicts'][:2]:
                                    result_text += f"      - {conflict['message']}\n"

                    results.append(result_text)

                elif entity_type == 'symptom':
                    diseases = self.query_disease_by_symptom(entity.get('name', ''))
                    if diseases:
                        disease_names = [d.get('name', '') for d in diseases]
                        result_text = f"症状: {entity.get('name', '')}\n"
                        result_text += f"可能关联的疾病: {', '.join(disease_names)}\n"
                        results.append(result_text)

                elif entity_type == 'drug':
                    diseases = self.query_disease_for_drug(entity.get('name', ''))
                    if diseases:
                        result_text = f"药物: {entity.get('name', '')}\n"
                        if entity.get('description'):
                            result_text += f"描述: {entity['description']}\n"
                        disease_names = [d.get('name', '') for d in diseases]
                        result_text += f"用于治疗: {', '.join(disease_names)}\n"
                        results.append(result_text)

        if not results:
            for entity_type in ['disease', 'symptom', 'drug']:
                for name, entity_id in self._index_cache.get(entity_type, {}).items():
                    if name in query_lower:
                        entity = self._get_entity(entity_id)
                        related = self.query_related_entities(entity.get('name', ''))
                        if related and related.get('relations'):
                            result_text = f"实体: {related['entity'].get('name', '')} ({related['type']})\n"
                            for rel in related['relations'][:5]:
                                if 'target' in rel:
                                    result_text += f"  - {rel['type']} -> {rel['target']}\n"
                                elif 'source' in rel:
                                    result_text += f"  - {rel['type']} <- {rel['source']}\n"
                            results.append(result_text)

        return '\n---\n'.join(results) if results else ''

    def get_context_string(self, query: str) -> str:
        return self.search(query)
