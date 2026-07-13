import os
import json
import argparse
from table_merge_utils import merge_cross_page_tables


special_types = ['table_footnote', 'table', 'chart', 'table_caption', 'image_footnote', 'image', 'image_caption', 'seal']
large_block_types = ['super', 'list', 'ref_block', 'equation_block', 'image_block']
supplement_types = ['page_title', 'page_number', 'page_footnote', 'header', 'aside_text', 'footer']

supplement_source_label_map = {
    'page_title': 'page_title',
    'page_number': 'page_number',
    'page_footnote': 'page_footnote',
    'header': 'header',
    'aside_text': 'aside_text',
    'footer': 'footer',
    'number': 'page_number',
    'footnote': 'page_footnote',
}

def cp_init(cp_type="",title="",metadata="",content="",level=-1,location=None,block_ids=None,source_block_ids=None):
    # Create a component
    cp = {
        'type': cp_type,
        'title': title,
        'metadata': metadata,
        'content': content,
        'level': level,
        'location': [] if not location else location,
        'block_ids': [] if not block_ids else block_ids,
        'source_block_ids': [] if source_block_ids is None else source_block_ids,
    }
    return cp


def construct_json_tree(input_file, output_dir, txt_dir):
    with open(input_file, 'r', encoding='utf-8') as f:
        elements = json.load(f)
    for element in elements:
        source_label = element.get('source_label')
        if element.get('type') == 'text' and source_label in supplement_source_label_map:
            element['type'] = supplement_source_label_map[source_label]
    elements = merge_cross_page_tables(elements)
    
    def get_text_components(elements):
        text_components = []
        contd_list = []
        cur_text_title = "Default Title"
        cur_text_cp = cp_init(cp_type="text", title = cur_text_title, level=1)

        for element in elements:
            if element["type"] == "title" and element["level"] < 0:
                element["type"] = "text"

            if element["type"] == "title":
                cur_text_title = element['content']
                if cur_text_cp['title'] != "Default Title" or cur_text_cp['content'] != "":
                    text_components.append(cur_text_cp)
                src_block_id = element.get('source_block_id')
                src_block_ids_list = [src_block_id] if src_block_id else []
                cur_text_cp = cp_init(cp_type="text", title = cur_text_title, level = element['level'],
                    location = [{'bbox':element['bbox'], 'page':element['page']}],
                    block_ids = [element['id']],
                    source_block_ids = src_block_ids_list)

            elif element["type"] not in special_types + large_block_types + supplement_types:
                if element['contd'] >= 0:
                    contd_list.append(element['contd'])
                contd_label = '<|txt_contd|>' if element['id'] in contd_list else '<|txt_split|>'
                cur_text_cp['content'] = cur_text_cp['content'] + contd_label + element['content'] if cur_text_cp['content'] else element['content']
                cur_text_cp['location'].append({'bbox':element['bbox'], 'page':element['page']})
                cur_text_cp['block_ids'].append(element['id'])
                # Collect source_block_id for traceability
                src_id = element.get('source_block_id')
                if src_id and src_id not in cur_text_cp['source_block_ids']:
                    cur_text_cp['source_block_ids'].append(src_id)

        text_components.append(cur_text_cp)

        return text_components
    
    def construct_by_level(text_components):
        # Initialize the root and stack
        root = cp_init(cp_type="root", level=0)
        root['children'] = []
        stack = [{'node': root, 'level': 0}]
        
        # Traverse in reading order
        for cp in text_components:

            cp['children'] = []
            level = cp['level'] if cp['level']> 0 else 100
            
            # Pop until a higher level (small number)
            while stack[-1]["level"] >= level:
                stack.pop()
            parent = stack[-1]["node"]
        
            # Link to the parent
            parent["children"].append(cp)
            
            # Push
            stack.append({"node": cp, "level": level})
        
        return root

    text_tree = construct_by_level(get_text_components(elements))
    def add_special_elements(text_tree, elements):
        visual_components = []
        # Track which footnote/caption block ids have been linked to a parent
        linked_block_ids = set()
        for element in elements:
            if element['type'] in ['table', 'chart', 'image', 'seal', 'image_block']:
                locations = element.get('merged_locations', [{'bbox':element['bbox'], 'page':element['page']}])
                block_ids = element.get('merged_block_ids', [element['id']])
                # Collect source_block_ids for traceability (support both single and merged blocks)
                src_ids = element.get('merged_source_block_ids', [])
                if not src_ids:
                    src_id = element.get('source_block_id')
                    if src_id:
                        src_ids = [src_id]
                visual_component = cp_init(cp_type=element['type'], content = element['content'], level = element['image'],
                    location = locations, block_ids = block_ids, source_block_ids = src_ids)
                visual_component['children'] = []
                # Preserve image file path when available
                if element.get('img_path'):
                    visual_component['img_path'] = element['img_path']
                
                for elem in elements:
                    if elem['image'] == element['id']:
                        linked_block_ids.add(elem['id'])
                        # Create independent child node for caption/footnote
                        elem_src = elem.get('source_block_id')
                        elem_src_ids = [elem_src] if elem_src else []
                        child_cp = cp_init(
                            cp_type=elem['type'],
                            content=elem['content'],
                            level=elem.get('level', -1),
                            location=[{'bbox': elem['bbox'], 'page': elem['page']}],
                            block_ids=[elem['id']],
                            source_block_ids=elem_src_ids,
                        )
                        if 'caption' in elem['type']:
                            child_cp['title'] = elem['content']
                        if 'footnote' in elem['type']:
                            child_cp['metadata'] = elem['content']
                        if elem.get('img_path'):
                            child_cp['img_path'] = elem['img_path']
                        child_cp['children'] = []
                        visual_component['children'].append(child_cp)
                visual_components.append(visual_component)

        # Handle orphan footnote/caption blocks that were not linked to any parent image/table
        for element in elements:
            if element['type'] in ['image_footnote', 'table_footnote', 'image_caption', 'table_caption']:
                if element['id'] in linked_block_ids:
                    continue  # Already linked to a parent, skip
                # Create as a standalone visual component
                src_id = element.get('source_block_id')
                src_ids = [src_id] if src_id else []
                orphan_component = cp_init(
                    cp_type=element['type'],
                    content=element['content'],
                    level=element.get('image', -1),
                    location=[{'bbox': element['bbox'], 'page': element['page']}],
                    block_ids=[element['id']],
                    source_block_ids=src_ids,
                )
                if 'caption' in element['type']:
                    orphan_component['title'] = element['content']
                if 'footnote' in element['type']:
                    orphan_component['metadata'] = element['content']
                if element.get('img_path'):
                    orphan_component['img_path'] = element['img_path']
                orphan_component['children'] = []
                visual_components.append(orphan_component)

        # Collect components that should be nested under a parent
        # Use a set of ids (hashable) to track which components to remove
        to_remove_ids = set()
        for visual_component in visual_components:
            for v_cp in visual_components:
                if visual_component is v_cp:
                    continue
                if visual_component['level'] in v_cp['block_ids']:
                    v_cp['children'].append(visual_component)
                    to_remove_ids.add(id(visual_component))
                    break  # Each component can only have one parent

        # Safely remove nested components from the top-level list
        visual_components = [vc for vc in visual_components if id(vc) not in to_remove_ids]
        
        def get_node_by_id(root, idx):
            if idx in root['block_ids']:
                return root
            for children in root['children']:
                check_child = get_node_by_id(children, idx)
                if check_child != None:
                    return check_child
            return None

        def find_former_title(elements, idx):
            former_title = 0
            for element in elements:
                if element['type'] == 'title' and element['id'] < idx and element['id'] > former_title:
                    former_title = element['id']
            return former_title


        for visual_component in visual_components:
            
            idx = visual_component['level'] if visual_component['level'] >= 0 else find_former_title(elements, min(visual_component['block_ids']))
            tree_node = get_node_by_id(text_tree, idx)
            # If no parent found (e.g., no titles in document or before this component),
            # attach to root as a fallback
            if tree_node is None:
                tree_node = text_tree
            if tree_node:
                tree_node['children'].append(visual_component)

        return text_tree

    add_special_elements(text_tree, elements)


    def add_supplement(text_tree, elements):
        exist = []
        for element in elements:
            if element['type'] in supplement_types:
                title = f"Page {element['page']} - {element['type']}"
                cnt = 0
                while title in exist:
                    cnt += 1
                    title = f"Page {element['page']} - {element['type']} - {cnt}"
                exist.append(title)
                src_block_id = element.get('source_block_id')
                src_block_ids_list = [src_block_id] if src_block_id else []
                supp_component = cp_init(cp_type=element['type'], title = title, metadata = element['content'], content = element['content'],
                    location = [{'bbox':element['bbox'], 'page':element['page']}],
                    block_ids = [element['id']],
                    source_block_ids = src_block_ids_list)
                text_tree['children'].append(supp_component)

    add_supplement(text_tree, elements)

    with open(os.path.join(output_dir, os.path.basename(input_file)), 'w', encoding='utf-8') as f:
        json.dump(text_tree, f, ensure_ascii=False, indent=4)



    def traverse_tree(node, depth=0, lines_list=None):

        if lines_list is None:
            lines_list = []
        
        indent = ' ' * (depth * 4)
        title = node.get('title', 'N/A')
        data = node.get('content', '')
        
        if not data:
            data = ""
        data_preview = data[:30] + ('...' if len(data) > 30 else '')
        
        line = f"{indent}{title}|{data_preview}"
        lines_list.append(line)
        
        children = node.get('children', [])
        for child in children:
            traverse_tree(child, depth + 1, lines_list)
        
        return lines_list
    
    output_lines = []
    tree_lines = traverse_tree(text_tree)
    output_lines.extend(tree_lines)
    txt_file = os.path.join(txt_dir, os.path.basename(input_file)[:-4] + "txt")
    with open(txt_file, 'w', encoding='utf-8') as f:
        for line in output_lines:
            f.write(line + '\n')
    
def parse_args():
    parser = argparse.ArgumentParser(description="Build JSON trees from post-processing inference outputs.")
    parser.add_argument("--input-dir", required=True, help="Directory containing inference output JSON files.")
    parser.add_argument("--output-dir", required=True, help="Directory used to store complete JSON trees.")
    parser.add_argument("--txt-dir", required=True, help="Directory used to store text tree previews.")
    return parser.parse_args()


def main():
    args = parse_args()
    os.makedirs(args.output_dir, exist_ok=True)
    os.makedirs(args.txt_dir, exist_ok=True)
    for file in sorted(os.listdir(args.input_dir)):
        if not file.endswith(".json"):
            continue
        input_file = os.path.join(args.input_dir, file)
        construct_json_tree(input_file, args.output_dir, args.txt_dir)


if __name__ == "__main__":
    main()
