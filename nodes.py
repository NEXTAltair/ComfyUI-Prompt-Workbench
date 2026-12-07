import json
import re


def normalize_output_prompt(prompt):
    value = "" if prompt is None else str(prompt)
    value = re.sub(r"[ \t]*,?[ \t]*(?:\r\n|\r|\n)+[ \t]*", ", ", value).strip()
    # Drop empty segments ("a, , b" / "a,,b"); an escaped comma (\,) is a
    # literal character inside a tag and never starts a segment boundary.
    value = re.sub(r"(?<!\\),\s*(?:,\s*)+", ", ", value)
    value = re.sub(r"^(?:,\s*)+", "", value)
    value = re.sub(r"(?:,\s*)+$", "", value).rstrip()
    return f"{value}," if value else ""


def normalize_structured_prompt(prompt):
    """Normalize line endings and outer whitespace while keeping section layout."""
    value = "" if prompt is None else str(prompt)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in value.split("\n")]
    return "\n".join(lines).strip()


def _coerce_enabled(value, default=True):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("0", "false", "no", "off", ""):
        return False
    if text in ("1", "true", "yes", "on"):
        return True
    return default


def _split_tag_items(text):
    raw = "" if text is None else str(text)
    if not raw.strip():
        return []
    # Split only on top-level commas or newlines while keeping brackets, quotes, and escapes intact.
    open_to_close = {"(": ")", "[": "]", "{": "}", "<": ">"}
    close_chars = set(open_to_close.values())
    stack = []
    in_quote = None
    escaped = False
    items = []
    buf = []

    for ch in raw:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\":
            buf.append(ch)
            escaped = True
            continue
        if in_quote:
            buf.append(ch)
            if ch == in_quote:
                in_quote = None
            continue
        if ch == '"':
            buf.append(ch)
            in_quote = ch
            continue
        if ch in open_to_close:
            stack.append(open_to_close[ch])
            buf.append(ch)
            continue
        if ch in close_chars and stack and stack[-1] == ch:
            stack.pop()
            buf.append(ch)
            continue
        if not stack and ch in (",", "\n", "\r"):
            token = "".join(buf).strip()
            if token:
                items.append(token)
            buf = []
            continue
        buf.append(ch)

    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


def _merge_unique_tags(first_text, second_text, normalize_tags=True):
    seen = set()
    merged = []
    for item in _split_tag_items(first_text) + _split_tag_items(second_text):
        key = re.sub(r"\s+", " ", item.strip().lower())
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return ", ".join(merged)


class PromptWorkbench:
    """Normalize the edited prompt before passing it to the next node."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "prompt": (
                    "STRING",
                    {"default": "", "multiline": True, "dynamicPrompts": True},
                ),
            }
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("prompt",)
    FUNCTION = "emit_prompt"
    CATEGORY = "prompt/Prompt Workbench"
    DESCRIPTION = "Edit structured tags and pass a flat, comma-terminated prompt as STRING."

    def emit_prompt(self, prompt=""):
        return (normalize_output_prompt(prompt),)


class DynamicOptionalInputs(dict):
    """Optional INPUT_TYPES mapping that accepts dynamic frontend-created STRING sockets."""

    def __contains__(self, key):
        return True

    def __getitem__(self, key):
        if super().__contains__(key):
            return super().__getitem__(key)
        return ("STRING", {"forceInput": True})


class DynamicReturnTypes(tuple):
    """Tuple-compatible RETURN_TYPES reporting 'STRING' for dynamic slots >= len(self)."""

    def __getitem__(self, index):
        if isinstance(index, int) and index >= super().__len__():
            return "STRING"
        return super().__getitem__(index)


def _strip_section_brackets(title, fallback):
    text = str(title or "").strip()
    if not text:
        return fallback
    text = re.sub(r"^#+\s*", "", text).strip()
    for open_b, close_b in (("【", "】"), ("[", "]"), ("［", "］")):
        if text.startswith(open_b) and text.endswith(close_b) and len(text) >= 2:
            text = text[1:-1].strip()
            break
    text = re.sub(r"[:：]+$", "", text).strip()
    return text or fallback


def _set_nested_json_value(root, raw_key, value, fallback_suffix=1):
    parts = [part.strip() for part in str(raw_key or "").split(".") if part.strip()]
    if len(parts) <= 1:
        base_key = parts[0] if parts else f"section_{fallback_suffix}"
        key = base_key
        suffix = fallback_suffix
        while key in root:
            key = f"{base_key}_{suffix}"
            suffix += 1
        root[key] = value
        return

    cursor = root
    for segment in parts[:-1]:
        existing = cursor.get(segment)
        if existing is None:
            cursor[segment] = {}
            cursor = cursor[segment]
        elif isinstance(existing, dict):
            cursor = existing
        else:
            cursor[segment] = {"_value": existing}
            cursor = cursor[segment]

    leaf = parts[-1]
    key = leaf
    suffix = fallback_suffix
    while key in cursor:
        key = f"{leaf}_{suffix}"
        suffix += 1
    cursor[key] = value


def _merge_dynamic_section_payload(sections_payload, dynamic_inputs, output_format="tags"):
    try:
        payload = json.loads(sections_payload) if sections_payload else None
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("sections"), list):
        return None

    wrap_braces = bool(payload.get("wrap_braces"))
    include_neg = bool(payload.get("include_negative_in_prompt"))
    nest_roles = bool(payload.get("nest_roles"))
    pos_blocks = []
    neg_blocks = []
    extra_outputs_by_id = {}
    fallback_output_ids = []

    for index, raw_section in enumerate(payload["sections"]):
        if not isinstance(raw_section, dict):
            continue
        sec_id = str(raw_section.get("id") or f"sec-{index + 1}")
        enabled = _coerce_enabled(raw_section.get("enabled"), default=True)
        wants_output = bool(raw_section.get("socket_output"))
        role = "negative" if raw_section.get("role") == "negative" else "positive"
        mode = "prose" if raw_section.get("mode") == "prose" else "tags"
        title = str(raw_section.get("title") or "").strip()
        socket_name = str(raw_section.get("socket_name") or title or f"Section {index + 1}").strip()
        base_text = str(raw_section.get("text") or "").strip()
        incoming = dynamic_inputs.get(socket_name)
        incoming_text = "" if incoming is None else str(incoming).strip()

        if incoming_text:
            if mode == "prose":
                if not base_text:
                    merged_text = incoming_text
                elif re.search(r"[,，。.;；]$", base_text):
                    merged_text = f"{base_text} {incoming_text}"
                else:
                    merged_text = f"{base_text}, {incoming_text}"
            else:
                merged_text = _merge_unique_tags(base_text, incoming_text, normalize_tags=True)
        else:
            merged_text = base_text

        if wants_output:
            extra_outputs_by_id[sec_id] = merged_text if enabled else ""
            fallback_output_ids.append(sec_id)

        if not enabled or not merged_text:
            continue
        entry = (title or f"section_{index + 1}", title, merged_text, mode)
        if role == "negative":
            neg_blocks.append(entry)
            if include_neg:
                pos_blocks.append(entry)
        else:
            pos_blocks.append(entry)

    raw_output_order = payload.get("output_order")
    if isinstance(raw_output_order, list) and raw_output_order:
        ordered_ids = [str(item) for item in raw_output_order if str(item) in extra_outputs_by_id]
        for sec_id in fallback_output_ids:
            if sec_id not in ordered_ids:
                ordered_ids.append(sec_id)
    else:
        ordered_ids = fallback_output_ids
    extra_outputs = [extra_outputs_by_id[sec_id] for sec_id in ordered_ids]

    def render_blocks(blocks, apply_braces=False, is_negative=False):
        if not blocks and not (output_format == "json" and not is_negative and nest_roles and neg_blocks):
            return ""
        if output_format == "json":
            if is_negative:
                return normalize_structured_prompt("\n\n".join(text for _, _, text, _ in blocks))
            obj = {}
            for idx, (fallback_key, title, text, _) in enumerate(blocks):
                base_key = _strip_section_brackets(title, fallback_key or f"section_{idx + 1}")
                _set_nested_json_value(obj, base_key, text, fallback_suffix=idx + 1)
            if nest_roles:
                wrapped = {}
                if obj:
                    wrapped["positive"] = obj
                if neg_blocks:
                    if len(neg_blocks) == 1 and not neg_blocks[0][1]:
                        wrapped["negative"] = neg_blocks[0][2]
                    else:
                        neg_obj = {}
                        for idx, (fallback_key, title, text, _) in enumerate(neg_blocks):
                            base_key = _strip_section_brackets(title, fallback_key or f"negative_{idx + 1}")
                            _set_nested_json_value(neg_obj, base_key, text, fallback_suffix=idx + 1)
                        wrapped["negative"] = neg_obj
                return json.dumps(wrapped, ensure_ascii=False, indent=2) if wrapped else ""
            return json.dumps(obj, ensure_ascii=False, indent=2)
        if output_format == "structured":
            rendered = [
                (f"{title}\n{text}" if (title and not is_negative) else text)
                for _, title, text, _ in blocks
            ]
            body = normalize_structured_prompt("\n\n".join(rendered))
            return f"{{\n{body}\n}}" if apply_braces and body else body
        if any(mode == "prose" for _, _, _, mode in blocks):
            # Same ", " join as the frontend so toggling a section socket never reshapes the prompt.
            return normalize_structured_prompt(", ".join(text for _, _, text, _ in blocks))
        return normalize_output_prompt(", ".join(text for _, _, text, _ in blocks))

    return (
        render_blocks(pos_blocks, apply_braces=wrap_braces, is_negative=False),
        render_blocks(neg_blocks, apply_braces=False, is_negative=True),
        *extra_outputs,
    )


class PromptWorkbenchFork:
    """Normalize structured or multi-section prompts with optional dynamic section input sockets."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "prompt": (
                    "STRING",
                    {"default": "", "multiline": True, "dynamicPrompts": True},
                ),
            },
            "optional": DynamicOptionalInputs(
                {
                    "negative": (
                        "STRING",
                        {"default": "", "multiline": True, "dynamicPrompts": True},
                    ),
                    "output_format": (
                        ["tags", "structured", "json"],
                        {"default": "tags"},
                    ),
                    "sections_payload": (
                        "STRING",
                        {"default": "", "multiline": False},
                    ),
                }
            ),
        }

    RETURN_TYPES = DynamicReturnTypes(("STRING", "STRING"))
    RETURN_NAMES = ("prompt", "negative")
    FUNCTION = "emit_prompt"
    CATEGORY = "prompt/Prompt Workbench"
    DESCRIPTION = "Edit structured tags or multi-section prompts and pass STRING outputs."

    def emit_prompt(self, prompt="", negative="", output_format="tags", sections_payload="", **kwargs):
        dynamic_inputs = {
            str(key): str(val)
            for key, val in kwargs.items()
            if val is not None and str(val).strip() != ""
        }
        has_section_outputs = False
        has_pos_prose = False
        has_neg_prose = False
        if sections_payload:
            try:
                parsed_payload = json.loads(sections_payload)
                if isinstance(parsed_payload, dict) and isinstance(parsed_payload.get("sections"), list):
                    for sec in parsed_payload["sections"]:
                        if not isinstance(sec, dict):
                            continue
                        if bool(sec.get("socket_output")):
                            has_section_outputs = True
                        if _coerce_enabled(sec.get("enabled"), default=True) and sec.get("mode") == "prose":
                            if sec.get("role") == "negative":
                                has_neg_prose = True
                                if bool(parsed_payload.get("include_negative_in_prompt")):
                                    has_pos_prose = True
                            else:
                                has_pos_prose = True
            except (TypeError, ValueError, json.JSONDecodeError):
                has_section_outputs = False
        if dynamic_inputs or has_section_outputs:
            merged = _merge_dynamic_section_payload(sections_payload, dynamic_inputs, output_format=output_format)
            if merged is not None:
                return merged
            if dynamic_inputs:
                extra = ", ".join(dynamic_inputs.values())
                prompt = f"{prompt}\n{extra}" if str(prompt or "").strip() else extra

        if output_format in ("structured", "json"):
            return (
                normalize_structured_prompt(prompt),
                normalize_structured_prompt(negative),
            )
        return (
            normalize_structured_prompt(prompt) if has_pos_prose else normalize_output_prompt(prompt),
            normalize_structured_prompt(negative) if has_neg_prose else normalize_output_prompt(negative),
        )


NODE_CLASS_MAPPINGS = {
    "PromptWorkbench": PromptWorkbench,
    "PromptWorkbenchFork": PromptWorkbenchFork,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "PromptWorkbench": "Prompt Workbench",
    "PromptWorkbenchFork": "Prompt Workbench (Fork)",
}
