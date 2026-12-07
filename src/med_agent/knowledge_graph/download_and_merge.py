import os
import json
import requests
from typing import Dict, List


def download_diseasekg_cnshema(output_dir: str):
    url = "https://raw.githubusercontent.com/nuolade/DiseaseKG/master/medical.json"
    output_file = os.path.join(output_dir, "diseasekg_cnshema.json")
    
    if os.path.exists(output_file):
        print(f"DiseaseKG already exists at {output_file}")
        return output_file
    
    try:
        print("Downloading DiseaseKG (cnSchema) from GitHub...")
        response = requests.get(url, timeout=60)
        response.raise_for_status()
        
        with open(output_file, 'w', encoding='utf-8') as f:
            f.write(response.text)
        
        print(f"DiseaseKG downloaded to {output_file}")
        return output_file
    except Exception as e:
        print(f"Failed to download DiseaseKG: {e}")
        return None


def download_cmkg(output_dir: str):
    urls = [
        ("https://raw.githubusercontent.com/WENGSYX/CMKG/main/data/disease.json", "cmkg_disease.json"),
        ("https://raw.githubusercontent.com/WENGSYX/CMKG/main/data/drug.json", "cmkg_drug.json"),
        ("https://raw.githubusercontent.com/WENGSYX/CMKG/main/data/symptom.json", "cmkg_symptom.json")
    ]
    
    downloaded_files = []
    for url, filename in urls:
        output_file = os.path.join(output_dir, filename)
        if os.path.exists(output_file):
            print(f"CMKG file already exists: {output_file}")
            downloaded_files.append(output_file)
            continue
        
        try:
            print(f"Downloading CMKG {filename}...")
            response = requests.get(url, timeout=60)
            response.raise_for_status()
            
            with open(output_file, 'w', encoding='utf-8') as f:
                f.write(response.text)
            
            print(f"CMKG {filename} downloaded to {output_file}")
            downloaded_files.append(output_file)
        except Exception as e:
            print(f"Failed to download CMKG {filename}: {e}")
    
    return downloaded_files


def convert_diseasekg_to_unified_format(input_file: str, output_file: str):
    with open(input_file, 'r', encoding='utf-8') as f:
        data = json.load(f)
    
    entities = {}
    relations = []
    entity_id_counter = 1
    
    for item in data:
        disease_name = item.get("疾病名称", "")
        if not disease_name:
            continue
        
        disease_id = f"d_dkg_{entity_id_counter}"
        entity_id_counter += 1
        
        entities[disease_id] = {
            "id": disease_id,
            "name": disease_name,
            "type": "disease",
            "aliases": item.get("别名", []),
            "description": item.get("简介", ""),
            "category": item.get("疾病分类", ""),
            "source": "DiseaseKG_cnSchema"
        }
        
        symptoms = item.get("症状", [])
        for symptom in symptoms:
            symptom_id = f"s_dkg_{symptom}"
            if symptom_id not in entities:
                entities[symptom_id] = {
                    "id": symptom_id,
                    "name": symptom,
                    "type": "symptom",
                    "aliases": [],
                    "source": "DiseaseKG_cnSchema"
                }
            relations.append({
                "source": disease_id,
                "target": symptom_id,
                "type": "has_symptom"
            })
        
        drugs = item.get("药品", [])
        for drug in drugs:
            drug_id = f"drug_dkg_{drug}"
            if drug_id not in entities:
                entities[drug_id] = {
                    "id": drug_id,
                    "name": drug,
                    "type": "drug",
                    "aliases": [],
                    "source": "DiseaseKG_cnSchema"
                }
            relations.append({
                "source": disease_id,
                "target": drug_id,
                "type": "treated_by"
            })
        
        examinations = item.get("检查", [])
        for exam in examinations:
            exam_id = f"exam_dkg_{exam}"
            if exam_id not in entities:
                entities[exam_id] = {
                    "id": exam_id,
                    "name": exam,
                    "type": "examination",
                    "aliases": [],
                    "source": "DiseaseKG_cnSchema"
                }
            relations.append({
                "source": disease_id,
                "target": exam_id,
                "type": "requires_exam"
            })
    
    unified_data = {
        "entities": entities,
        "relations": relations,
        "metadata": {
            "source": "DiseaseKG (cnSchema)",
            "total_entities": len(entities),
            "total_relations": len(relations)
        }
    }
    
    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(unified_data, f, ensure_ascii=False, indent=2)
    
    print(f"DiseaseKG converted: {len(entities)} entities, {len(relations)} relations")
    return output_file


def convert_cmkg_to_unified_format(input_files: List[str], output_file: str):
    entities = {}
    relations = []
    
    for input_file in input_files:
        if not os.path.exists(input_file):
            continue
        
        with open(input_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        if isinstance(data, list):
            for item in data:
                name = item.get("name", "") or item.get("疾病", "") or item.get("药物", "") or item.get("症状", "")
                if not name:
                    continue
                
                entity_type = item.get("type", "") or item.get("类别", "")
                if not entity_type:
                    if "疾病" in item or "disease" in str(item).lower():
                        entity_type = "disease"
                    elif "药物" in item or "drug" in str(item).lower():
                        entity_type = "drug"
                    elif "症状" in item or "symptom" in str(item).lower():
                        entity_type = "symptom"
                
                entity_id = f"cmkg_{entity_type}_{name}"
                entities[entity_id] = {
                    "id": entity_id,
                    "name": name,
                    "type": entity_type,
                    "aliases": item.get("aliases", []),
                    "description": item.get("description", ""),
                    "source": "CMKG"
                }
    
    unified_data = {
        "entities": entities,
        "relations": [],
        "metadata": {
            "source": "CMKG (Chinese Medical Knowledge Graph)",
            "total_entities": len(entities),
            "total_relations": 0
        }
    }
    
    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(unified_data, f, ensure_ascii=False, indent=2)
    
    print(f"CMKG converted: {len(entities)} entities")
    return output_file


def merge_all_knowledge_graphs(input_files: List[str], output_file: str):
    all_entities = {}
    all_relations = []
    
    for input_file in input_files:
        if not os.path.exists(input_file):
            continue
        
        with open(input_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        entities = data.get("entities", {})
        relations = data.get("relations", [])
        
        all_entities.update(entities)
        all_relations.extend(relations)
    
    merged_data = {
        "entities": all_entities,
        "relations": all_relations,
        "metadata": {
            "source": "Merged: DiseaseKG (cnSchema) + CMKG + Custom",
            "total_entities": len(all_entities),
            "total_relations": len(all_relations)
        }
    }
    
    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(merged_data, f, ensure_ascii=False, indent=2)
    
    print(f"Merged KG: {len(all_entities)} entities, {len(all_relations)} relations")
    return output_file


if __name__ == "__main__":
    output_dir = "/home/jetson/Desktop/med-agent_ws/src/med_agent/knowledge_graph"
    os.makedirs(output_dir, exist_ok=True)
    
    diseasekg_file = download_diseasekg_cnshema(output_dir)
    cmkg_files = download_cmkg(output_dir)
    
    converted_files = []
    if diseasekg_file:
        converted_files.append(convert_diseasekg_to_unified_format(
            diseasekg_file, 
            os.path.join(output_dir, "diseasekg_unified.json")
        ))
    
    if cmkg_files:
        converted_files.append(convert_cmkg_to_unified_format(
            cmkg_files,
            os.path.join(output_dir, "cmkg_unified.json")
        ))
    
    all_files = converted_files + [os.path.join(output_dir, "medical_kg.json")]
    merge_all_knowledge_graphs(
        all_files,
        os.path.join(output_dir, "merged_medical_kg.json")
    )
    
    print("Knowledge graph integration completed!")
