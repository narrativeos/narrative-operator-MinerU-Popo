"""parsing — split from get_json_tree.py (docs/refactor_giant_files.md)."""

from model_utils import *


def parse_string_notype(input_string):
    prefix1 = "<image>\nTruncation Detection: "
    prefix2 = "<image>\nTitle Level Analysis: "
    if input_string.startswith(prefix1):
        content = input_string[len(prefix1):]
    elif input_string.startswith(prefix2):
        content = input_string[len(prefix2):]
    else:
        content = input_string
    
    content = '\n' + content
    parts = content.split("\n<|id|>")
    
    if parts and parts[0] == "":
        parts = parts[1:]
    
    results = []
    
    for part in parts:
        if not part.strip():
            continue
        
        page_split = part.split("<|page|>")
        id_value = page_split[0].strip()
        
        box_split = page_split[1].split("<|box|>")
        page_value = box_split[0].strip()
        
        content_split = box_split[1].split("<|content|>")
        box_value = content_split[0].strip()
        content_value = content_split[1].strip() if len(content_split) > 1 else ""
        
        item = {
            'id': id_value,
            'page': int(page_value),
            'box': box_value,
            'content': content_value
        }
        results.append(item)
    return results


def parse_string_type(input_string):
    prefix = "<image>\nImage-Text Correlation Analysis: "
    if input_string.startswith(prefix):
        content = input_string[len(prefix):]
    else:
        content = input_string
    
    content = '\n' + content
    parts = content.split("\n<|id|>")
    if parts and parts[0] == "":
        parts = parts[1:]
    
    results = []
    
    for part in parts:
        if not part.strip():
            continue

        type_split = part.split("<|type|>")
        id_value = type_split[0].strip()

        page_split = type_split[1].split("<|page|>")
        type_value = page_split[0].strip()
        
        box_split = page_split[1].split("<|box|>")
        page_value = box_split[0].strip()
        
        content_split = box_split[1].split("<|content|>")
        box_value = content_split[0].strip()
        content_value = content_split[1].strip() if len(content_split) > 1 else ""
        
        item = {
            'id': id_value,
            'type': type_value,
            'page': int(page_value),
            'box': box_value,
            'content': content_value
        }
        results.append(item)
    return results
