import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

json_path = "../../../espf/config/datacache/telemetry_dictionary.json"
html_path = "../../devguide/devguide_telemetry_dictionary.html"
nvm_path = "../../../espf/config/nvm_appcfg/inc/nvm_app_defs.inc"
dc_types_path = "../../../espf/config/datacache/DataCacheTypes.fidl"
dc_attr_path = "../../../espf/config/datacache/DataCache.fidl"

def main():
    print(f"[i] Generating telemetry_dictionary.json in {json_path}")
    nvm_data = extract_nvm_app_defs(nvm_path, json_path, dc_types_path, dc_attr_path)
    with open(json_path, "w", encoding="utf-8") as f: json.dump(nvm_data, f, indent=2)
    with open(json_path, 'r', encoding='utf-8') as f: json_data = json.load(f)   

    print(f"[i] Generating HTML file to: {html_path}")
    html_doc = html_template(json_data, nvm_path, dc_types_path, dc_attr_path, json_path)
    with open(html_path, 'w', encoding='utf-8') as f: f.write(html_doc)
    print("[i] Builds finished successfully.")    
 
_DEFINE_RE            =  re.compile(r"^\s*#define\s+([A-Za-z_][A-Za-z0-9_]*)\s+\(?\s*([0-9]+)\s*[UuLl]*\s*\)?",re.MULTILINE)
_TELEMETRY_BLOCK_RE   =  re.compile(r"NVM_BLOCK_DEFAULTS_START\(\s*telemetry_preset_cfg_(\d+)\s*,\s*telemetry_preset_cfg_t\s*\)"r"(.*?)"r"NVM_BLOCK_DEFAULTS_END\(\s*telemetry_preset_cfg_\1\s*,\s*telemetry_preset_cfg_t\s*\)",re.DOTALL)
_MODE_HEADER_RE       =  re.compile(r"//\s*preset\s*#\s*\d+\s*defaults:\s*([A-Za-z0-9_]+)\s*mode",re.IGNORECASE)
_SLOT_RE              =  re.compile(r"\[\s*(\d+)\s*\]\s*=\s*\{([^{}]*)\}", re.DOTALL)
_FIELD_RE             =  re.compile(r"\.u16Data_id\s*=\s*([A-Za-z0-9_]+)\s*,"r".*?\.bActive\s*=\s*(true|false)\s*,"r".*?\.u32Acq_period_ms\s*=\s*([A-Za-z0-9_]+)",re.DOTALL)
_INSTANCE_COMMENT_RE  =  re.compile(r"//\s*Telemetry instance\s+(\d+)\s+configuration", re.IGNORECASE)
_STRUCT_RE            =  re.compile(r"struct\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{([^{}]*)\}", re.DOTALL)
_BODY_TOKEN_RE        =  re.compile(r"<\*\*(?P<comment>.*?)\*\*>"r"|(?P<type>[A-Za-z_][A-Za-z0-9_]*)(?P<array>\s*\[\s*\]\s*)?\s+"r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*(?:\r?\n|$)",re.DOTALL,)
_DESC_RE              =  re.compile(r"@description:\s*(.*?)(?=@details:|\bsize\s*=|@size:|$)", re.IGNORECASE | re.DOTALL)
_SIZE_RE              =  re.compile(r"\bsize\s*=\s*(\d+)", re.IGNORECASE)
_UNIT_RE              =  re.compile(r"\[\s*(?![^\]]*[=:@])(?![^\]]*\bsize\b)(?!(?:boolean|bool|enum|none|reserved|bytes?|flag)\b)(?!\d)\s*([^\[\]\s]+)\s*\]",re.IGNORECASE)
_WS_RE                =  re.compile(r"\s+")
_DATACACHE_ATTR_RE    =  re.compile(r"<\*\*(.*?)\*\*>\s*attribute\s+([A-Za-z0-9_]+)\s+([A-Za-z0-9_]+)",re.DOTALL,)
_DATACACHE_ID_RE      =  re.compile(r"@details:\s*id\s*=\s*(0x[0-9A-Fa-f]+)", re.IGNORECASE)
_DC_ATTR_PREFIX       = "DC_ATTR_ID_"
_DC_ATTR_SUFFIX       = "_DATA"
_INVALID_TOKENS       = {"INVALID_TLM_SLOT_ASSIGNMENT","INVALID_BEACON_SLOT_ASSIGNMENT",}

def _load_macros(inc_text: str) -> Dict[str, int]:
    macros: Dict[str, int] = {}
    for name, value in _DEFINE_RE.findall(inc_text):
        macros[name] = int(value)
    return macros

def _resolve_int(token: str, macros: Dict[str, int]) -> "int | str":
    token = token.strip()
    if token in macros:
        return macros[token]
    cleaned = token.rstrip("UuLl")
    if cleaned.lstrip("-").isdigit():
        return int(cleaned)
    return token

def _dc_attribute_name(raw_token: str) -> Optional[str]:
    if raw_token in _INVALID_TOKENS:
        return None
    name = raw_token
    if name.startswith(_DC_ATTR_PREFIX):
        name = name[len(_DC_ATTR_PREFIX) :]
    if name.endswith(_DC_ATTR_SUFFIX):
        name = name[: -len(_DC_ATTR_SUFFIX)]
    return name

def _parse_instance_descriptions(inc_text: str) -> Dict[str, str]:
    return {m.group(1): f"Telemetry instance {m.group(1)}" for m in _INSTANCE_COMMENT_RE.finditer(inc_text)}

def _parse_telemetry_instances(inc_text: str, macros: Dict[str, int]) -> List[Tuple[str, List[Tuple[str, List[dict]]]]]:
    instances = []
    for match in _TELEMETRY_BLOCK_RE.finditer(inc_text):
        instance_num, body = match.group(1), match.group(2)
        headers = list(_MODE_HEADER_RE.finditer(body))
        modes = []
        for i, header in enumerate(headers):
            mode_name = header.group(1).upper()
            start = header.end()
            end = headers[i + 1].start() if i + 1 < len(headers) else len(body)
            mode_body = body[start:end]

            slots = []
            for slot_match in _SLOT_RE.finditer(mode_body):
                slot_id = int(slot_match.group(1))
                slot_body = slot_match.group(2)
                field_match = _FIELD_RE.search(slot_body)
                if not field_match:
                    continue
                raw_id, active_str, period_token = field_match.groups()
                slots.append(
                    {
                        "slot_id": slot_id,
                        "dc_attribute_raw": raw_id,
                        "dc_attribute": _dc_attribute_name(raw_id),
                        "period_ms": _resolve_int(period_token, macros),
                        "active": active_str == "true",
                    }
                )
            slots.sort(key=lambda s: s["slot_id"])
            modes.append((mode_name, slots))
        instances.append((instance_num, modes))
    return instances

def _clean_text(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _parse_fidl_structs(fidl_text: str) -> Dict[str, List[dict]]:
    structs: Dict[str, List[dict]] = {}
    for struct_match in _STRUCT_RE.finditer(fidl_text):
        struct_name, body = struct_match.group(1), struct_match.group(2)
        fields: List[dict] = []
        pending_comment = ""
        for tok in _BODY_TOKEN_RE.finditer(body):
            if tok.group("comment") is not None:
                pending_comment += tok.group("comment") + " "
                continue
            field_type = tok.group("type")
            is_array = bool(tok.group("array"))
            field_name = tok.group("name")
            if field_name is None:
                continue
            description = ""
            size = None
            if pending_comment:
                size_match = _SIZE_RE.search(pending_comment)
                if size_match:
                    size = int(size_match.group(1))

                desc_match = _DESC_RE.search(pending_comment)
                if desc_match:
                    description = _clean_text(desc_match.group(1))
                else:
                    cleaned_comment = re.sub(
                        r"<\*\*|\*\*>", "", pending_comment
                    )
                    cleaned_comment = re.sub(
                        r"@details:|@description:",
                        "",
                        cleaned_comment,
                        flags=re.IGNORECASE,
                    )
                    cleaned_comment = re.sub(
                        r"\bsize\s*=\s*\d+",
                        "",
                        cleaned_comment,
                        flags=re.IGNORECASE,
                    )
                    description = _clean_text(cleaned_comment)

            unit_match = _UNIT_RE.search(description)
            unit = unit_match.group(1).strip() if unit_match else None
            if unit is None and is_array and size is not None:
                unit = f"size={size}"
            fields.append(
                {
                    "Parameter": field_name,
                    "Type": f"{field_type}[]" if is_array else field_type,
                    "Unit": unit,
                    "Description": description,
                }
            )
            pending_comment = ""
        if fields:
            structs[struct_name] = fields
    return structs


def _parse_datacache_attributes(dc_attr_text: str) -> Dict[str, dict]:
    attr_info: Dict[str, dict] = {}
    for match in _DATACACHE_ATTR_RE.finditer(dc_attr_text):
        comment_block = match.group(1)
        attr_type = match.group(2)
        attr_name = match.group(3)

        id_match = _DATACACHE_ID_RE.search(comment_block)
        desc_match = _DESC_RE.search(comment_block)

        attr_id = id_match.group(1) if id_match else "UNKNOWN"
        attr_desc = _clean_text(desc_match.group(1)) if desc_match else ""

        meta = {"id": attr_id, "description": attr_desc}

        attr_info[attr_type] = meta
        norm_name = attr_name.upper()
        if norm_name.endswith("_DATA"):
            norm_name = norm_name[:-5]
        attr_info[norm_name] = meta
    return attr_info


def _resolve_struct_fields(dc_attribute: str, structs: Dict[str, List[dict]], overrides: Dict[str, str]) -> Tuple[List[dict], Optional[str]]:
    if dc_attribute in overrides:
        target = overrides[dc_attribute]
        return structs.get(target, []), (target if target in structs else None)
    if dc_attribute in structs:
        return structs[dc_attribute], dc_attribute

    def normalize(s: str) -> str:
        s = s.lower().replace("_", "")
        for suffix in ("type", "telemetry", "data"):
            if s.endswith(suffix):
                s = s[: -len(suffix)]
        return s

    target_norm = normalize(dc_attribute)
    for struct_name in structs:
        if normalize(struct_name) == target_norm:
            return structs[struct_name], struct_name
    return [], None

def extract_nvm_app_defs(nvm_path: str, json_path: str, dc_types_path: str, dc_attr_path: str, instance_descriptions: Optional[Dict[str, str]] = None, attribute_struct_overrides: Optional[Dict[str, str]] = None,verbose: bool = True) -> dict:
    inc_text = Path(nvm_path).read_text(encoding="utf-8", errors="replace")
    fidl_text = Path(dc_types_path).read_text(encoding="utf-8", errors="replace")
    dc_attr_text = Path(dc_attr_path).read_text(encoding="utf-8", errors="replace")

    instance_descriptions = instance_descriptions or {}
    attribute_struct_overrides = attribute_struct_overrides or {}
    macros = _load_macros(inc_text)
    auto_descriptions = _parse_instance_descriptions(inc_text)
    raw_instances = _parse_telemetry_instances(inc_text, macros)
    structs = _parse_fidl_structs(fidl_text)
    datacache_attrs = _parse_datacache_attributes(dc_attr_text)
    unmatched: List[str] = []
    result_instances = []

    for instance_num, modes in raw_instances:
        instance_id = f"instance_{instance_num}"
        description = instance_descriptions.get(instance_num, auto_descriptions.get(instance_num, f"Telemetry instance {instance_num}"))
        mode_list = []
        for mode_name, slots in modes:
            slot_list = []
            for slot in slots:
                dc_attribute = slot["dc_attribute"]
                slot_data = {
                    "slot_id": slot["slot_id"],
                    "dc_attribute": dc_attribute,
                    "period_ms": slot["period_ms"],
                    "active": slot["active"],
                    "data": [],
                }
                if dc_attribute is not None:
                    fields, matched_name = _resolve_struct_fields(
                        dc_attribute, structs, attribute_struct_overrides
                    )
                    if matched_name is None:
                        unmatched.append(
                            f"{instance_id}/{mode_name}[{slot['slot_id']}]: {dc_attribute}"
                        )

                    dc_meta = datacache_attrs.get(dc_attribute, {})
                    slot_data["attribute_id"] = dc_meta.get("id", "UNKNOWN")
                    slot_data["attribute_description"] = dc_meta.get(
                        "description", ""
                    )
                    slot_data["data"] = fields
                slot_list.append(slot_data)
            mode_list.append({"mode_name": mode_name, "slots": slot_list})
        result_instances.append(
            {
                "instance_id": instance_id,
                "description": description,
                "modes": mode_list,
            }
        )
    result = {"instances": result_instances}
    Path(json_path).write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result

def html_template(json_data, nvm_dir, dc_types_dir, dc_attr_dir, json_dir): 
    html_header = """
    <!doctype html>
    <html lang="en" class="no-js">
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Telemetry - EnduroSat On-Board Computer SDK Documentation</title>
        <link rel="stylesheet" href="../assets/stylesheets/main.2afb09e1.min.css">
        <link rel="stylesheet" href="../assets/stylesheets/palette.06af60db.min.css">
        <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
        <link rel="stylesheet" href="https://fonts.googleapis.com/css?family=Roboto:300,300i,400,400i,700,700i%7CRoboto+Mono:400,400i,700,700i&display=fallback">
        <style>
            :root {
                --md-text-font: "Roboto";
                --md-code-font: "Roboto Mono";
            }
            html.glightbox-open { overflow: initial; height: 100%; }
            .gslide-title { margin-top: 0px; user-select: text; }
            .gslide-desc { color: #666; user-select: text; }
            .gslide-image img { background: white; }
            .gscrollbar-fixer { padding-right: 15px; }
            .gdesc-inner { font-size: 0.75rem; }
            body[data-md-color-scheme="slate"] .gdesc-inner { background: var(--md-default-bg-color);}
            body[data-md-color-scheme="slate"] .gslide-title { color: var(--md-default-fg-color);}
            body[data-md-color-scheme="slate"] .gslide-desc { color: var(--md-default-fg-color);}
            
            /* Creates an explicit border offset on the left side of the screen */
            .md-main__inner {
                padding-left: 2.5rem !important; /* Increase/decrease this value to adjust distance */
                padding-right: 2.5rem !important;
            }
        </style>
        <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/KaTeX/0.16.7/katex.min.css">
        <link href="../assets/stylesheets/glightbox.min.css" rel="stylesheet"/>
        <script src="../assets/javascripts/glightbox.min.js"></script>
    </head><!doctype html>
    <body dir="ltr" data-md-color-scheme="default" data-md-color-primary="black" data-md-color-accent="indigo">
    </body>
    </html>
    """
    html_body = generate_mkdocs_html(json_data, nvm_dir, dc_types_dir, dc_attr_dir, json_dir)
    html_file = html_header + html_body
    return html_file

FILE_HEADERS = [
    ("Signature", "6 bytes", "-", "signature 'ESTLM\\0'"),
    ("Version", "4 bytes", "-", "file format version"),
    ("Next Write Offset", "4 bytes", "-", "offset of the last write position"),
    ("Reserved", "4 bytes", "-", "reserved for future use"),
    ("File Complete", "1 byte", "boolean", "file writing completion flag"),
    ("CRC16", "2 bytes", "-", "Calculated over the header")
]

FRAME_HEADERS = [
    ("Unix timestamp", "4 bytes", "-", "Unix timestamp"),
    ("Sub-second timestamp", "2 bytes", "0.1 ms", "Sub-second timestamp relative to the Unix timestamp"),
    ("Message rolling counter", "1 byte", "-", "Message rolling counter"),
    ("ConOps mode", "1 byte", "enum", "OBC Operational Mode"),
    ("Message ID", "2 bytes", "-", "Message ID (maps to a DC attribute)"),
    ("Data status", "1 byte", "-", "Data status (from DC)"),
    ("Message length", "2 bytes", "bytes", "Message length (in bytes)"),
    ("CRC16", "2 bytes", "-", "CRC16 (over the entire frame)")
]

def generate_mkdocs_html(telemetry_data, nvm_dir, dc_types_dir, dc_attr_dir, json_dir):
    instances = telemetry_data.get("instances", [])
    def _infra_info():
        return f"""
        <div style="padding: 0 15px; color: var(--md-default-fg-color--light); font-size: 14px; margin-bottom: 1.5em;">
          <p style="margin-bottom: 5px;"><strong>File Structure:</strong></p>
          <ul style="margin: 0; padding-left: 20px;">
            <li>Instance Configurations: <code>{nvm_dir}</code></li>
            <li>Structure Definitions: <code>{dc_types_dir}</code></li>
            <li>Attribute ID Mapping: <code>{dc_attr_dir}</code></li>
            <li>Dictionary Output JSON: <code>{json_dir}</code></li>
          </ul>
        </div>"""

    def render_frame_rows(slot_item, show_file_header=False):
        rows = []
        slot_id = slot_item.get("slot_id", 0)
        dc_attr = slot_item.get("dc_attribute", "N/A")
        attr_id = slot_item.get("attribute_id", "N/A")
        data_items = slot_item.get("data", [])

        if show_file_header:
            rows.append(f'<tr><td rowspan="{len(FILE_HEADERS)}" style="font-weight: bold; background-color: var(--md-default-bg-color--light); vertical-align: top;">Telemetry File Header</td>')
            for i, (f_name, f_size, f_unit, f_desc) in enumerate(FILE_HEADERS):
                if i > 0: rows.append('<tr>')
                rows.append(f'<td><code>{f_name}</code></td><td><code>{f_size}</code></td><td style="color: var(--md-typeset-a-color); font-weight: 500;">{f_unit}</td><td>{f_desc}</td></tr>')
        rows.append(f'<tr><td rowspan="{len(FRAME_HEADERS)}" style="font-weight: bold; background-color: var(--md-default-bg-color--light); border-top: 2px solid var(--md-default-fg-color--lighter); vertical-align: top;">Frame Header<br><span style="font-size: 0.85em; font-weight: normal; color: var(--md-default-fg-color--light);">(Slot {slot_id})</span></td>')
        for i, (f_name, f_size, f_unit, f_desc) in enumerate(FRAME_HEADERS):
            if i > 0: rows.append('<tr>')
            f_desc_str = f"Mapped to DC Attribute: <strong>{attr_id}</strong>" if f_name == "Message ID" else f_desc
            border = ' border-top: 2px solid var(--md-default-fg-color--lighter);' if i == 0 else ''
            rows.append(f'<td style="{border}"><code>{f_name}</code></td><td style="{border}"><code>{f_size}</code></td><td style="color: var(--md-typeset-a-color); font-weight: 500;{border}">{f_unit}</td><td style="{border}">{f_desc_str}</td></tr>')
        rowspan = len(data_items) if data_items else 1
        sec_name = f"Message Data<br><span style='font-size: 0.85em; font-weight: normal; color: var(--md-default-fg-color--light);'>Struct: <strong>{dc_attr}</strong></span>"
        rows.append(f'<tr><td rowspan="{rowspan}" style="font-weight: bold; background-color: var(--md-default-bg-color--light); vertical-align: top;">{sec_name}</td>')
        if data_items:
            for i, param in enumerate(data_items):
                if i > 0: rows.append('<tr>')
                p_name, p_type = param.get("Parameter", "N/A"), param.get("Type", "N/A")
                p_unit = param.get("Unit") or "-"
                p_desc = param.get("Description", "").replace('\n', '<br>')
                rows.append(f'<td><code>{p_name}</code></td><td><code>{p_type}</code></td><td style="color: var(--md-typeset-a-color); font-weight: 500;">{p_unit}</td><td>{p_desc}</td></tr>')
        else:
            rows.append('<td colspan="4"><em style="color: gray;">No explicit telemetry parameters defined</em></td></tr>')
        return ''.join(rows)

    tab_btns = []
    for idx, inst in enumerate(instances):
        inst_id = inst.get("instance_id", f"inst_{idx}")
        btn_class = "md-button md-button--primary" if idx == 0 else "md-button"
        tab_btns.append(f'<button id="btn_{inst_id}" class="{btn_class} telemetry-tab-btn" onclick="switchTelemetryInstance(\'{inst_id}\')">{inst_id.upper()}</button>')
    tab_btns.append('<button id="btn_telemetry_file" class="md-button telemetry-tab-btn" onclick="switchTelemetryInstance(\'telemetry_file\')">TELEMETRY_FILE</button>')

    instance_views = []
    for idx, inst in enumerate(instances):
        inst_id = inst.get("instance_id", f"inst_{idx}")
        display = "block" if idx == 0 else "none"
        modes_html = []
        for mode in inst.get("modes", []):
            mode_name = mode.get("mode_name", "UNKNOWN_MODE")
            slots = mode.get("slots", [])
            open_attr = "open" if idx == 0 else ""
            slots_content = []
            if not slots:
                slots_content.append('<p style="padding: 10px 15px;"><em>No slot allocations configured for this mode.</em></p>')
            else:
                for slot in slots:
                    slot_id = slot.get("slot_id", 0)
                    dc_attr = slot.get("dc_attribute", "N/A")
                    attr_id = slot.get("attribute_id", "N/A")
                    period = slot.get("period_ms", 0)
                    is_active = slot.get("active", False)
                    status_text = "ACTIVE" if is_active else "DISABLED"
                    status_color = "#00c853" if is_active else "#ff5252"
                    tbl_rows = []
                    for param in slot.get("data", []):
                        p_desc = param.get("Description", "").replace('\n', '<br>')
                        tbl_rows.append(
                            f'<tr>'
                            f'<td style="word-break: break-word;"><code>{param.get("Parameter", "N/A")}</code></td>'
                            f'<td style="word-break: break-word;"><code>{param.get("Type", "N/A")}</code></td>'
                            f'<td style="word-break: break-word; color: var(--md-typeset-a-color); font-weight: 500;">{param.get("Unit", "-")}</td>'
                            f'<td style="word-break: break-word;">{p_desc}</td>'
                            f'</tr>'
                        )
                    data_table = f"""
                    <div class="md-typeset__scrollwrap" style="padding: 0 15px 15px;">
                    <div class="md-typeset__table" style="display: block; width: 100%;">
                        <table style="display: table !important; width: 100% !important; table-layout: fixed !important;">
                        <thead>
                            <tr>
                            <th style="width: 25% !important; word-break: break-word;">Parameter</th>
                            <th style="width: 25% !important; word-break: break-word;">Type</th>
                            <th style="width: 25% !important; word-break: break-word;">Unit</th>
                            <th style="width: 25% !important; word-break: break-word;">Description</th>
                            </tr>
                        </thead>
                        <tbody>{''.join(tbl_rows)}</tbody>
                        </table>
                    </div>
                    </div>""" if tbl_rows else ""

                    slots_content.append(f"""
                    <div class="admonition abstract">
                      <p class="admonition-title">Slot {slot_id}: {dc_attr}</p>
                      <p style="margin: 10px 15px;">Sampling Rate: <strong>{period} ms</strong> | Status: <span class="md-tag" style="background-color: {status_color}; color: white;">{status_text}</span> | Attribute ID: <code>{attr_id}</code></p>
                      {data_table}
                    </div>""")

            modes_html.append(f"""
            <details class="note" {open_attr}>
              <summary>MODE: {mode_name} <span class="md-tag" style="float: right;">{len(slots)} Slots</span></summary>
              {''.join(slots_content)}
            </details>""")
        instance_views.append(f'<div id="block_{inst_id}" class="telemetry-instance-view" style="display: {display};">{_infra_info()}{"".join(modes_html)}</div>')

    inst_options = [f'<option value="{inst.get("instance_id", f"inst_{idx}")}">{inst.get("instance_id", f"inst_{idx}").upper()}</option>' for idx, inst in enumerate(instances)]
    mode_options = [f'<option value="{m.get("mode_name", "UNKNOWN")}">{m.get("mode_name", "UNKNOWN")}</option>' for m in instances[0].get("modes", [])] if instances else []

    tf_blocks = []
    for idx, inst in enumerate(instances):
        inst_id = inst.get("instance_id", f"inst_{idx}")
        for mode in inst.get("modes", []):
            mode_name = mode.get("mode_name", "UNKNOWN_MODE")
            slots = mode.get("slots", [])
            block_key = f"{inst_id}_{mode_name}"
            initial_display = "block" if (idx == 0 and mode == inst["modes"][0]) else "none"

            if not slots:
                content = '<p style="padding: 10px 15px;"><em>No slot configurations available for this selection.</em></p>'
            else:
                all_rows = ''.join([render_frame_rows(s, show_file_header=(s_idx == 0)) for s_idx, s in enumerate(slots)])
                scope_all = f"""
                <div class="tf-scope-view tf-scope-all" style="display: block;">
                  <table>
                    <thead><tr><th style="width: 20%;">Section Scope</th><th style="width: 25%;">Field / Parameter</th><th style="width: 10%;">Size / Type</th><th style="width: 10%;">Unit</th><th style="width: 35%;">Description</th></tr></thead>
                    <tbody>{all_rows}</tbody>
                  </table>
                </div>"""
                
                dropdown_opts = ''.join([f'<option value="{s_idx}">Slot {s.get("slot_id")}: {s.get("dc_attribute")}</option>' for s_idx, s in enumerate(slots)])
                slot_panes = []
                for s_idx, s in enumerate(slots):
                    s_display = "block" if s_idx == 0 else "none"
                    slot_panes.append(f"""
                    <div id="slot_pane_{block_key}_{s_idx}" class="slot-content-pane-{block_key}" style="display: {s_display};">
                      <table>
                        <thead><tr><th style="width: 20%;">Section Scope</th><th style="width: 25%;">Field / Parameter</th><th style="width: 10%;">Size / Type</th><th style="width: 10%;">Unit</th><th style="width: 35%;">Description</th></tr></thead>
                        <tbody>{render_frame_rows(s, show_file_header=True)}</tbody>
                      </table>
                    </div>""")

                scope_ind = f"""
                <div class="tf-scope-view tf-scope-individual" style="display: none;">
                  <div style="margin-bottom: 15px;">
                    <label for="slot_dropdown_{block_key}" style="font-weight: 600; margin-right: 10px;">Select individual frame</label>
                    <select id="slot_dropdown_{block_key}" class="md-input slot-dropdown-selector" data-blockkey="{block_key}" onchange="switchSlotDropdown('{block_key}')" style="padding: 6px; border-radius: 4px; border: 1px solid var(--md-default-fg-color--lighter); background: var(--md-default-bg-color); color: var(--md-typeset-color);">
                      {dropdown_opts}
                    </select>
                  </div>
                  {''.join(slot_panes)}
                </div>"""
                content = scope_all + scope_ind

            tf_blocks.append(f"""
            <div id="tf_frame_block_{block_key}" class="tf-frame-subview" style="display: {initial_display}; padding: 0 15px;">
              <div class="md-typeset__scrollwrap"><div class="md-typeset__table">{content}</div></div>
            </div>""")

    instance_modes_map = {inst.get("instance_id"): [m.get("mode_name") for m in inst.get("modes", [])] for inst in instances}

    return f"""
    <div class="md-typeset" style="margin-top: 2em;">
    <div style="margin-bottom: 2em; display: flex; gap: 10px; flex-wrap: wrap;">
        {''.join(tab_btns)}
    </div>
    {''.join(instance_views)}
    <div id="block_telemetry_file" class="telemetry-instance-view" style="display: none;">
        {_infra_info()}
        <div style="margin-top: 1em; padding-top: 1.5em;">
        <h3 style="padding: 0 15px;">Telemetry File Layout</h3>
        <div style="display: flex; gap: 20px; margin: 0 15px 2em; flex-wrap: wrap; align-items: flex-end;">
            <div>
            <select id="tf_instance_select" class="md-input" onchange="updateTelemetryFrameView()" style="padding: 8px; border-radius: 4px; border: 1px solid var(--md-default-fg-color--lighter); background: var(--md-default-bg-color); color: var(--md-typeset-color);">
                {''.join(inst_options)}
            </select>
            </div>
            <div>
            <select id="tf_mode_select" class="md-input" onchange="updateTelemetryFrameView()" style="padding: 8px; border-radius: 4px; border: 1px solid var(--md-default-fg-color--lighter); background: var(--md-default-bg-color); color: var(--md-typeset-color);">
                {''.join(mode_options)}
            </select>
            </div>
            <div>
            <div style="display: flex; gap: 5px;">
                <button id="btn_scope_all" class="md-button md-button--primary" onclick="setTelemetryScope('all')" style="padding: 6px 12px; font-size: 0.85em;">All Frames</button>
                <button id="btn_scope_individual" class="md-button" onclick="setTelemetryScope('individual')" style="padding: 6px 12px; font-size: 0.85em;">Individual Frame</button>
            </div>
            </div>
        </div>
        {''.join(tf_blocks)}
        </div>
    </div>
    <div class="tf-total-bytes-container" style="margin-top: 15px; padding: 12px 15px; background: var(--md-default-bg-color--light); border-radius: 4px; border: 1px solid var(--md-default-fg-color--lighter); display: flex; justify-content: space-between; align-items: center;">
        <span style="font-weight: 600; color: var(--md-typeset-color);">Telemetry Data Size:</span>
        <span style="font-family: SFMono-Regular, Consolas, Menlo, monospace; font-weight: bold; font-size: 1.1em; background: var(--md-typeset-a-color); color: #fff; padding: 4px 10px; border-radius: 4px;"><span id="tf_total_bytes_val">0</span> Bytes</span>
    </div>
    </div>

    <script>
        const instanceModesData = {json.dumps(instance_modes_map)};
        let currentGlobalScope = 'all';

        function switchTelemetryInstance(targetId) {{
            document.querySelectorAll('.telemetry-instance-view').forEach(v => v.style.display = 'none');
            document.querySelectorAll('.telemetry-tab-btn').forEach(b => b.classList.remove('md-button--primary'));
            document.getElementById('block_' + targetId).style.display = 'block';
            document.getElementById('btn_' + targetId).classList.add('md-button--primary');
        }}

        function setTelemetryScope(scope) {{
            currentGlobalScope = scope;
            document.getElementById('btn_scope_all').classList.toggle('md-button--primary', scope === 'all');
            document.getElementById('btn_scope_individual').classList.toggle('md-button--primary', scope === 'individual');
            updateTelemetryFrameView();
        }}

        function switchSlotDropdown(blockKey) {{
            const dropdown = document.getElementById('slot_dropdown_' + blockKey);
            if (!dropdown) return;
            document.querySelectorAll('[id^="slot_pane_' + blockKey + '_"]').forEach(p => p.style.display = 'none');
            const targetPane = document.getElementById('slot_pane_' + blockKey + '_' + dropdown.value);
            if (targetPane) targetPane.style.display = 'block';
            calculateActiveTableBytes();
        }}
        window.switchSlotDropdown = switchSlotDropdown;

        function updateTelemetryFrameView() {{
            const instSelect = document.getElementById('tf_instance_select');
            const modeSelect = document.getElementById('tf_mode_select');
            const selectedInst = instSelect.value;
            const availableModes = instanceModesData[selectedInst] || [];
            const currentModeSelection = modeSelect.value;
            
            modeSelect.innerHTML = '';
            availableModes.forEach(m => {{
                const opt = document.createElement('option');
                opt.value = opt.textContent = m;
                if (m === currentModeSelection) opt.selected = true;
                modeSelect.appendChild(opt);
            }});
            if (!availableModes.includes(modeSelect.value) && availableModes.length > 0) modeSelect.value = availableModes[0];
            
            document.querySelectorAll('.tf-frame-subview').forEach(s => s.style.display = 'none');
            const targetBlock = document.getElementById('tf_frame_block_' + selectedInst + '_' + modeSelect.value);
            if (targetBlock) {{
                targetBlock.style.display = 'block';
                const allView = targetBlock.querySelector('.tf-scope-all');
                const indView = targetBlock.querySelector('.tf-scope-individual');
                if (allView && indView) {{
                    allView.style.display = currentGlobalScope === 'all' ? 'block' : 'none';
                    indView.style.display = currentGlobalScope === 'all' ? 'none' : 'block';
                }}
            }}
            calculateActiveTableBytes();
        }}

        function calculateActiveTableBytes() {{
            const typeToBytes = {{
                'uint8':1, 'int8':1, 'char':1, 'bool':1, 'boolean':1,
                'uint16':2, 'int16':2, 'uint32':4, 'int32':4, 'float':4,
                'uint64':8, 'int64':8, 'double':8
            }};
            const FILE_HEADER_BYTES = 21, FRAME_HEADER_BYTES = 13, FRAME_FOOTER_BYTES = 2;
            let totalBytes = 0;

            const instSelect = document.getElementById('tf_instance_select');
            const modeSelect = document.getElementById('tf_mode_select');
            if (!instSelect || !modeSelect) return;

            const blockKey = instSelect.value + '_' + modeSelect.value;
            const activeBlock = document.getElementById('tf_frame_block_' + blockKey);
            if (!activeBlock) return;

            function parseRowsForBytes(rows) {{
                let subTotal = 0;
                rows.forEach(row => {{
                    const hasSectionScope = row.cells[0].hasAttribute('rowspan');
                    const typeCell = row.cells[hasSectionScope ? 2 : 1];
                    const unitCell = row.cells[hasSectionScope ? 3 : 2];
                    if (typeCell && unitCell) {{
                        let typeStr = typeCell.textContent.trim().toLowerCase();
                        let unitStr = unitCell.textContent.trim().toLowerCase();
                        let baseType = typeStr.replace('[]', '');
                        if (typeToBytes[baseType]) {{
                            let baseSize = typeToBytes[baseType];
                            if (typeStr.includes('[]')) {{
                                const sizeMatch = unitStr.match(/size=(\\d+)/);
                                subTotal += sizeMatch ? (baseSize * parseInt(sizeMatch[1], 10)) : baseSize;
                            }} else {{
                                subTotal += baseSize;
                            }}
                        }}
                    }}
                }});
                return subTotal;
            }}

            if (currentGlobalScope === 'all') {{
                totalBytes += FILE_HEADER_BYTES;
                const dropdown = document.getElementById('slot_dropdown_' + blockKey);
                let slotCount = dropdown ? dropdown.options.length : 1;
                totalBytes += (slotCount * (FRAME_HEADER_BYTES + FRAME_FOOTER_BYTES));
                totalBytes += parseRowsForBytes(activeBlock.querySelectorAll('.tf-scope-all tbody tr'));
            }} else {{
                const dropdown = document.getElementById('slot_dropdown_' + blockKey);
                if (!dropdown) return;
                const activePane = document.getElementById('slot_pane_' + blockKey + '_' + dropdown.value);
                if (!activePane) return;
                totalBytes += FILE_HEADER_BYTES + FRAME_HEADER_BYTES + FRAME_FOOTER_BYTES;
                totalBytes += parseRowsForBytes(activePane.querySelectorAll('tbody tr'));
            }}

            const displayElement = document.getElementById('tf_total_bytes_val');
            if (displayElement) displayElement.textContent = totalBytes.toLocaleString();
        }}

        document.addEventListener("DOMContentLoaded", calculateActiveTableBytes);
    </script>
    """

if __name__ == "__main__":
    main()
