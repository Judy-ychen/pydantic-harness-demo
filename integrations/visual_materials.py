"""Create, select and expose visual candidates independently of HTTP."""

import datetime
import html
import json
import re
import uuid
from pydantic_ai.messages import ToolCallPart
from pydantic_ai_harness.ask_user import AskUserRequest, AskUserAnswer, AskUserResponse, ask_user_result
from .storage import asset, load, save, upload_tos

PURPOSE = "pydantic-next-spike"
DEFAULT_REQUEST = {
    "questions": [
        {
            "header": "视觉方向",
            "question": "你更喜欢哪一种茶铺视觉方向？",
            "multi_select": False,
            "options": [
                {"label": "东方雅致", "description": "米白、墨绿与留白，突出茶的产地和工艺。"},
                {"label": "轻盈极简", "description": "明亮背景和清晰商品网格，突出便捷浏览。"},
                {"label": "明快品牌", "description": "醒目色块和大标题，突出品牌与活动。"},
            ],
        }
    ]
}


def request_for(manifest):
    return AskUserRequest.from_tool_call(
        ToolCallPart(
            tool_name="ask_user_question", tool_call_id=manifest["tool_call_id"], args=manifest["request"]
        )
    )


def candidate_html(index, label):
    palettes = [
        ("#f4f0e8", "#224739", "#d5b477", "Georgia,serif"),
        ("#f8faf9", "#22443e", "#c5ddd0", "Arial,sans-serif"),
        ("#f7eddb", "#bc3f2b", "#e7b75b", "Arial,sans-serif"),
    ]
    bg, ink, accent, font = palettes[index]
    layout = "grid-template-columns:1.4fr 1fr" if index != 1 else "grid-template-columns:1fr 1fr"
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(label)} · 视觉样例</title><style>
*{{box-sizing:border-box}}body{{margin:0;background:{bg};color:{ink};font-family:{font};padding:34px 6vw}}a{{color:inherit;text-decoration:none}}
nav{{display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid {ink}30;padding-bottom:22px}}nav strong{{font-size:24px;letter-spacing:4px}}nav span{{font:14px Arial,sans-serif}}
main{{max-width:1200px;margin:44px auto}}.hero{{display:grid;{layout};gap:44px;align-items:center}}.eyebrow{{font:12px Arial,sans-serif;letter-spacing:4px}}h1{{font-size:clamp(42px,6vw,84px);font-weight:{"500" if index == 0 else "800"};line-height:1.12;margin:22px 0}}p{{line-height:1.8}}.disc{{aspect-ratio:1;border-radius:{"50%" if index == 0 else "24px"};background:radial-gradient(circle at 35% 30%,{accent} 0 15%,transparent 16%),repeating-radial-gradient(circle at 55% 55%,{ink}15 0 3px,transparent 4px 16px),{accent}66;display:grid;place-items:center;font-size:88px}}
button{{background:{ink};color:{bg};border:0;border-radius:{"0" if index == 0 else "28px"};padding:14px 26px;font:16px Arial,sans-serif}}.items{{display:grid;grid-template-columns:repeat(3,1fr);gap:20px;margin-top:52px}}article{{border-top:1px solid {ink}50;padding-top:18px}}article .swatch{{height:100px;background:{accent}88;border-radius:12px;display:grid;place-items:center;font-size:38px}}article h2{{font-size:20px}}small{{font:12px Arial,sans-serif}}@media(max-width:640px){{.hero{{grid-template-columns:1fr}}.disc{{max-height:280px}}.items{{gap:12px}}}}
</style><nav><strong>山野茶铺</strong><span>茶品 / 产地 / 我们</span></nav><main><section class="hero"><div><div class="eyebrow">TEA FROM THE MOUNTAINS</div><h1>{["一盏茶，<br>一段山野。", "把好茶，<br>带进每一天。", "今天，<br>喝点不一样。"][index]}</h1><p>从山间到杯中，感受茶叶的清香与四季。<br>这是供比较配色与布局的代表页面。</p><button type="button" disabled>浏览茶品 · 展示样例</button></div><div class="disc" aria-label="茶叶纹理装饰">茶</div></section><section class="items">{"".join('<article><div class="swatch">' + symbol + "</div><h2>" + name + "</h2><p>" + text + "</p><small>演示内容 · 无购买功能</small></article>" for symbol, name, text in [("叶", "春日绿茶", "清新、轻盈，像山间的第一缕风。"), ("山", "山野乌龙", "花香与焙火，层次丰富。"), ("日", "温润红茶", "柔和醇厚，适合悠闲的午后。")])}</section></main><footer><small>{html.escape(label)} · 独立视觉候选，不修改现有应用。</small></footer></html>""".encode()


def validate_owner(owner):
    if not isinstance(owner, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", owner):
        raise ValueError(
            "init requires --owner with 16–128 ASCII letters, digits, underscores or hyphens. "
            "For an independent set, try --owner local-visual-demo-01."
        )


async def initialize(db, owner, request=None, tool_call_id=None, html_paths=None):
    validate_owner(owner)
    if tool_call_id is not None and (not isinstance(tool_call_id, str) or not tool_call_id.strip()):
        raise ValueError("nonempty-original-tool-id-required")
    imported = None
    if html_paths is not None:
        if len(html_paths) != 3 or (any(html_paths) and not all(html_paths)):
            raise ValueError("html-a-b-c-must-be-provided-together")
        if all(html_paths):
            imported = []
            for path in html_paths:
                if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 8_000_000:
                    raise ValueError("regular-nonsymlink-HTML-file-required")
                data = path.read_bytes()
                data.decode("utf-8")  # Strict decode; preserve the original cloud bytes/hash.
                if b"\x00" in data:
                    raise ValueError("text-UTF8-HTML-required")
                imported.append(data)
    manifest = {
        "id": uuid.uuid4().hex,
        "owner": owner,
        "purpose": PURPOSE,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "generator": "agent-cloud-html-readback" if imported else "fixed-host-lightweight-pages",
        "bound_to_model": tool_call_id is not None,
        "tool_call_id": tool_call_id or "standalone-" + uuid.uuid4().hex,
        "request": request or DEFAULT_REQUEST,
        "candidates": [],
        "choices": [],
    }
    req = request_for(manifest)
    if len(req.questions) != 1 or req.questions[0].multi_select or len(req.questions[0].options) != 3:
        raise ValueError("Use a single question with exactly three options and multi_select set to false.")
    directions = []
    for option in req.questions[0].options:
        matches = [
            i
            for i, preset in enumerate(DEFAULT_REQUEST["questions"][0]["options"])
            if option.label.startswith(preset["label"])
        ]
        if len(matches) != 1:
            raise ValueError("Use option labels starting with 东方雅致, 轻盈极简 and 明快品牌.")
        directions.append(matches[0])
    if len(set(directions)) != 3:
        raise ValueError("Each of the three visual directions must appear exactly once.")
    for index, option in enumerate(req.questions[0].options):
        direction = directions[index]  # a=东方, b=极简, c=品牌 even if AskUser changes its option order.
        data = imported[direction] if imported else candidate_html(direction, option.label)
        material = await asset(db, data, "text/html; charset=utf-8")
        if imported:
            material["imported_filename"] = html_paths[direction].name
            material["source_direction"] = ("a-oriental", "b-minimal", "c-brand")[direction]
        manifest["candidates"].append(
            {
                "id": chr(65 + index),
                "label": option.label,
                "description": option.description or "",
                "html": material,
                "image": None,
            }
        )
    save(db, manifest)
    return manifest


def candidate(manifest, candidate_id):
    for item in manifest["candidates"]:
        if item["id"] == candidate_id:
            return item
    raise ValueError("unknown-candidate")


async def attach(db, set_id, candidate_id, path):
    manifest = load(db, set_id)
    item = candidate(manifest, candidate_id)
    if item["image"] is not None:
        raise ValueError("existing-screenshot-refused-preserve-history")
    data = path.read_bytes()
    content_type = (
        "image/png"
        if data.startswith(b"\x89PNG\r\n\x1a\n")
        else "image/jpeg"
        if data.startswith(b"\xff\xd8\xff")
        else "image/webp"
        if data.startswith(b"RIFF") and data[8:12] == b"WEBP"
        else None
    )
    if content_type is None:
        raise ValueError("png-jpeg-webp-screenshot-required")
    item["image"] = await asset(db, data, content_type)
    save(db, manifest)
    return manifest


async def choose(db, set_id, candidate_id, custom_answer="", storage=None):
    if not isinstance(set_id, str) or not re.fullmatch("[0-9a-f]{32}", set_id):
        raise ValueError("invalid-set-id")
    manifest = load(db, set_id)
    option = candidate(manifest, candidate_id)
    if not isinstance(custom_answer, str) or len(custom_answer) > 1000:
        raise ValueError("invalid-custom-answer")
    req = request_for(manifest)
    answer = (
        AskUserAnswer(header=req.questions[0].header, custom_answer=custom_answer.strip())
        if custom_answer.strip()
        else AskUserAnswer(header=req.questions[0].header, selected=(option["label"],))
    )
    result = ask_user_result(req, AskUserResponse(answers=(answer,)))
    choices = manifest["choices"]
    # Retrying the current answer after a lost acknowledgement must not add a second entry.
    if not choices or choices[-1]["candidate_id"] != candidate_id or choices[-1]["tool_result"] != result:
        choices.append({
            "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "candidate_id": candidate_id,
            "answer_text": custom_answer.strip() or option["label"],
            "tool_call_id": manifest["tool_call_id"],
            "tool_result": result,
            "agent_delivery": "not-sent",
        })
        save(db, manifest)
    status = _catalog_status(manifest, storage)
    if status == "pending":
        try:
            await upload_tos(db, set_id, storage=storage, only_new=True)
        except Exception:
            status = "failed"
        else:
            status = "synced"
    return dict(choices[-1], local_saved=True, remote_sync=status)


def _catalog_status(manifest, storage):
    if not manifest.get("remote_catalog_key"):
        return "disabled"
    if storage is None:
        return "unavailable"
    if "revision" not in manifest or manifest.get("remote_revision") != manifest["revision"]:
        return "pending"
    return "synced"


def public_manifest(manifest, storage=None):
    clean = json.loads(json.dumps(manifest))
    clean.pop("remote_catalog_key", None)
    for item in clean["candidates"]:
        for kind in ("html", "image"):
            if item[kind] is not None:
                item[kind].pop("remote", None)
                item[kind]["url"] = f"/material/{clean['id']}/{item['id']}/{kind}"
    clean["remote_sync"] = _catalog_status(manifest, storage)
    clean["agent_delivery"] = "not-sent"
    return clean
