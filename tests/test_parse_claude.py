import json
import pytest
from hc.parse_claude import parse
from hc.lines import read_complete_lines

def _w(p, recs, tail=""):
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs) + tail, encoding="utf-8")

BASE = {"sessionId": "s1", "timestamp": "2026-10-01T00:00:00Z", "cwd": "/w", "isSidechain": False}

def test_user_msg_and_tool_call(tmp_path):
    p = tmp_path / "s1.jsonl"
    _w(p, [
        {**BASE, "type": "user", "message": {"role": "user", "content": "테스트 돌려줘"}},
        {**BASE, "type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest -q"}}]}},
    ])
    r = parse(p)
    kinds = [(e.kind, e.tool, e.text) for e in r.events]
    assert ("user_msg", "", "테스트 돌려줘") in kinds
    assert ("tool_call", "Bash", "pytest -q") in kinds

def test_tool_error_gets_tool_name_and_sig(tmp_path):
    p = tmp_path / "s1.jsonl"
    _w(p, [
        {**BASE, "type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "x"}}]}},
        {**BASE, "type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True,
            "content": [{"type": "text", "text": "Exit code 127: command not found"}]}]}},
    ])
    err = [e for e in parse(p).events if e.kind == "tool_error"][0]
    assert err.tool == "Bash" and err.text.startswith("Exit code 127") and len(err.error_sig) == 12

def test_denial_and_hook_error(tmp_path):
    p = tmp_path / "s1.jsonl"
    _w(p, [
        {**BASE, "type": "user", "toolDenialKind": "permission-rule", "message": {"content": [{"type": "tool_result", "tool_use_id": "zz", "is_error": True, "content": "denied"}]}},
        {**BASE, "type": "system", "hookErrors": ["Failed with non-blocking status code: EAGAIN"]},
    ])
    kinds = [e.kind for e in parse(p).events]
    assert "permission_denied" in kinds and "hook_error" in kinds
    assert kinds.count("tool_error") == 0  # 거부는 tool_error로 중복 계상하지 않는다

def test_meta_and_sidechain_user_skipped(tmp_path):
    p = tmp_path / "s1.jsonl"
    _w(p, [
        {**BASE, "type": "user", "isMeta": True, "message": {"content": "<command-name>/x</command-name>"}},
        {**BASE, "isSidechain": True, "type": "user", "message": {"content": "서브에이전트 지시"}},
    ])
    assert [e for e in parse(p).events if e.kind == "user_msg"] == []

def test_unknown_types_counted(tmp_path):
    p = tmp_path / "s1.jsonl"
    _w(p, [{**BASE, "type": "brand-new-thing"}, {**BASE, "type": "attachment"}])
    r = parse(p)
    assert r.records == 2 and r.unknown == 1

def test_partial_last_line_not_consumed(tmp_path):
    p = tmp_path / "s1.jsonl"
    _w(p, [{**BASE, "type": "user", "message": {"content": "첫 줄"}}], tail='{"type": "user", "mess')
    r = parse(p)
    assert len(r.events) == 1
    full = p.read_bytes()
    assert r.end == full.index(b"\n") + 1

def test_resume_from_offset(tmp_path):
    p = tmp_path / "s1.jsonl"
    _w(p, [{**BASE, "type": "user", "message": {"content": "a"}}])
    end = parse(p).end
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({**BASE, "type": "user", "message": {"content": "b"}}) + "\n")
    r = parse(p, start=end)
    assert [e.text for e in r.events] == ["b"]

def test_bad_json_line_skipped(tmp_path):
    p = tmp_path / "s1.jsonl"
    p.write_text("not json\n" + json.dumps({**BASE, "type": "user", "message": {"content": "ok"}}) + "\n")
    assert [e.text for e in parse(p).events] == ["ok"]

def test_read_complete_lines(tmp_path):
    p = tmp_path / "f"
    p.write_bytes(b"a\nb\nc")
    lines, end = read_complete_lines(p, 0)
    assert lines == ["a", "b"] and end == 4

# --- CLI가 세션 파일에 함께 적는 요청·흐름 기록: 알려진 꼴, 분석 대상 아님 ---
# 키 이름과 type 값은 실제 세션 파일에서 센 꼴이고, 값은 전부 지어낸 것이다.
_SID = {"sessionId": "s1"}
NO_SIGNAL_RECORDS = {
    "api-request": {**_SID, "type": "api-request", "id": "req-1", "timestamp": "2026-12-01T00:00:00Z", "version": "9.9.9",
                    "querySource": "main", "shapeHash": "h1", "requestDigest": "d1", "base": "b1", "keep": 0,
                    "tail": ["h2"], "cacheControl": [], "echoWireToolInputs": False, "thread": {"type": "none"},
                    "params": {"model": "m", "betas": [], "max_tokens": 1, "thinking": {"type": "adaptive"}}},
    "api-request-blob": {**_SID, "type": "api-request-blob", "hash": "h2",
                         "message": {"role": "user", "content": "요청에 실린 사본"}},
    "api-request-route": {**_SID, "type": "api-request-route", "provider": "p", "credential": "c"},
    "api-request-shape": {**_SID, "type": "api-request-shape", "shapeHash": "h1", "timestamp": "2026-12-01T00:00:00Z",
                          "version": "9.9.9", "shape": {"system": [], "tools": []}},
    "data-flow-records": {**_SID, "type": "data-flow-records", "v": 1, "records": [], "snapshot": True},
    "data-flow-incomplete": {**_SID, "type": "data-flow-incomplete", "v": 1, "codes": ["x"]},
    "derived-from": {**_SID, "type": "derived-from", "v": 1, "sessions": ["s0"]},
    "session-owner": {**_SID, "type": "session-owner", "accountUuid": "a-1"},
    "tools-used": {**_SID, "type": "tools-used", "tools": ["Bash", "Read"]},
    "call-started": {**_SID, "type": "call-started", "timestamp": "2026-12-01T00:00:01Z", "toolUseId": "t1", "name": "Bash",
                     "input": {"command": "pytest -q"}, "promptUuid": "p1", "lastRowUuid": "r1"},
}

@pytest.mark.parametrize("name", sorted(NO_SIGNAL_RECORDS))
def test_no_signal_record_is_known_and_emits_nothing(tmp_path, name):
    p = tmp_path / "s1.jsonl"
    _w(p, [NO_SIGNAL_RECORDS[name]])
    r = parse(p)
    assert (r.records, r.unknown, r.malformed, r.events) == (1, 0, 0, [])

def test_no_signal_set_matches_fixture_and_is_known():
    from hc.parse_claude import KNOWN_TYPES, NO_SIGNAL_TYPES
    assert NO_SIGNAL_TYPES == set(NO_SIGNAL_RECORDS) and NO_SIGNAL_TYPES < KNOWN_TYPES

def test_request_copies_are_not_counted_as_user_messages(tmp_path):
    # 요청 사본(api-request-blob)의 user 내용·hookErrors 는 이벤트가 되지 않는다. 대화의 정본은 user 레코드다
    p = tmp_path / "s1.jsonl"
    _w(p, [{**BASE, "type": "user", "message": {"role": "user", "content": "테스트 돌려줘"}},
           {**_SID, "type": "api-request-blob", "hash": "h9", "hookErrors": ["E"],
            "message": {"role": "user", "content": "테스트 돌려줘"}},
           {**_SID, "type": "api-request-blob", "hash": "ha",
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True,
                                                     "content": "Exit code 1"}]}}])
    r = parse(p)
    assert [(e.kind, e.text) for e in r.events] == [("user_msg", "테스트 돌려줘")] and r.unknown == 0

@pytest.mark.parametrize("t", ["api-request-new", "api-request-", "api_request", "data-flow", "API-REQUEST", "tools-used2"])
def test_lookalike_types_stay_unknown(tmp_path, t):
    # 이름 전체로만 받는다. 비슷한 이름의 새 꼴은 계속 unknown 으로 세어 비율 경고에 걸린다
    p = tmp_path / "s1.jsonl"
    _w(p, [{**_SID, "type": t}, NO_SIGNAL_RECORDS["api-request"]])
    r = parse(p)
    assert r.records == 2 and r.unknown == 1

@pytest.mark.parametrize("t", [None, 7])
def test_non_string_type_stays_unknown(tmp_path, t):
    p = tmp_path / "s1.jsonl"
    _w(p, [{**_SID, "type": t}, {**_SID}])
    r = parse(p)
    assert r.records == 2 and r.unknown == 2 and r.events == []

# --- call-started: 도구 호출 시작 표지. 같은 호출이 assistant tool_use 로 남으므로 읽지 않는다(tool_call 은 그쪽에서만) ---
def _started(tid="t1", name="Bash", inp=None):
    return {**NO_SIGNAL_RECORDS["call-started"], "toolUseId": tid, "name": name,
            "input": {"command": "pytest -q"} if inp is None else inp}

def _use(tid="t1", name="Bash"):
    return {**BASE, "type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": tid, "name": name, "input": {"command": "pytest -q"}}]}}

def _calls(r):
    return [(e.tool, e.text) for e in r.events if e.kind == "tool_call"]

@pytest.mark.parametrize("order", ["use_first", "started_first"])
def test_call_started_does_not_double_count_assistant_tool_use(tmp_path, order):
    p = tmp_path / "s1.jsonl"
    _w(p, [_use(), _started()] if order == "use_first" else [_started(), _use()])
    r = parse(p)
    assert r.unknown == 0 and _calls(r) == [("Bash", "pytest -q")]
    assert r.events[0].cwd == "/w"            # 남는 것은 assistant 레코드 쪽 이벤트다(기존 동작 그대로)

@pytest.mark.parametrize("order", ["use_first", "started_first"])
def test_call_pair_split_by_cursor_is_one_tool_call(tmp_path, order):
    # 증분 수집의 커서가 한 쌍 사이에 걸린 경우: 두 번에 나눠 읽어도 호출은 한 번만 남는다
    p = tmp_path / "s1.jsonl"
    first, second = (_use(), _started()) if order == "use_first" else (_started(), _use())
    _w(p, [first])
    r1 = parse(p)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(second) + "\n")
    r2 = parse(p, start=r1.end)
    assert _calls(r1) + _calls(r2) == [("Bash", "pytest -q")] and (r1.unknown, r2.unknown) == (0, 0)

def test_call_started_alone_is_not_a_tool_call(tmp_path):
    # 정해 둔 동작: assistant tool_use 가 없는 시작 표지는 tool_call 이 되지 않는다(여러 번 적혀도 같다)
    p = tmp_path / "s1.jsonl"
    _w(p, [_started("t7", "Read", {"file_path": "/w/a.py"}), _started("t7", "Read", {"file_path": "/w/a.py"}), _use("t8")])
    r = parse(p)
    assert (r.records, r.unknown) == (3, 0) and _calls(r) == [("Bash", "pytest -q")]

def test_call_started_does_not_name_tool_for_error(tmp_path):
    # 도구 이름 대응도 assistant tool_use 에서만 채운다(0.1.2 와 같다): 그 레코드가 읽은 범위에 없으면 이름은 빈 값
    p = tmp_path / "s1.jsonl"
    _w(p, [_started("t7"),
           {**BASE, "type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t7", "is_error": True,
                                                            "content": "Exit code 127: command not found"}]}}])
    err = [e for e in parse(p).events if e.kind == "tool_error"]
    assert len(err) == 1 and err[0].tool == ""

def test_call_started_does_not_rename_assistant_tool(tmp_path):
    p = tmp_path / "s1.jsonl"
    _w(p, [_use("t1", "Bash"), _started("t1", "Other"),
           {**BASE, "type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True,
                                                            "content": "boom"}]}}])
    r = parse(p)
    assert [e.tool for e in r.events if e.kind == "tool_error"] == ["Bash"] and _calls(r) == [("Bash", "pytest -q")]

@pytest.mark.parametrize("rec", [
    _started(None), _started(""), _started(7), _started(["t1"]),
    _started("t7", None), _started("t7", ""), _started("t7", {"n": 1}),
    _started("t7", "Bash", "pytest -q"), _started("t7", "Bash", ["a"]), _started("t7", "Bash", 3), _started("t7", "Bash", {}),
    {k: v for k, v in _started("t7").items() if k != "input"},
], ids=["id_none", "id_empty", "id_int", "id_list", "name_none", "name_empty", "name_dict",
        "input_str", "input_list", "input_int", "input_empty", "input_missing"])
def test_call_started_fields_are_not_read(tmp_path, rec):
    # 어느 칸도 읽지 않으므로 칸이 비거나 자료형이 달라도 같다: 모르는 레코드로 세지 않고 파일의 나머지를 깨지 않는다
    p = tmp_path / "s1.jsonl"
    _w(p, [rec, _use("t9"), {**BASE, "type": "user", "message": {"role": "user", "content": "다음"}}])
    r = parse(p)
    assert (r.records, r.unknown) == (3, 0) and _calls(r) == [("Bash", "pytest -q")]
    assert [e.text for e in r.events if e.kind == "user_msg"] == ["다음"]

# --- user 레코드의 배열 content: 직접 text 블록은 사람 발화다(이미지를 붙인 발화는 문자열이 아니라 배열로 적힌다) ---
def _user(content, **extra):
    return {**BASE, "type": "user", "message": {"role": "user", "content": content}, **extra}

def _t(text):
    return {"type": "text", "text": text}

def _msgs(r):
    return [e.text for e in r.events if e.kind == "user_msg"]

_IMG = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}
_ERR = {"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": [_t("Exit code 1: boom")]}
_OK = {"type": "tool_result", "tool_use_id": "t1", "content": [_t("도구가 돌려준 글")]}

def test_text_block_array_reads_like_string_content(tmp_path):
    # 검토 재현 입력: 같은 문장이 문자열이면 user_msg 1건이고 text 블록 배열이면 0건이었다
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    _w(a, [_user("다시는 지우지 마")])
    _w(b, [_user([_t("다시는 지우지 마")])])
    ra, rb = parse(a), parse(b)
    assert _msgs(ra) == _msgs(rb) == ["다시는 지우지 마"]
    assert (rb.records, rb.unknown, rb.malformed, len(rb.events)) == (1, 0, 0, 1)

@pytest.mark.parametrize("content,want", [
    ([_IMG, _t("이 화면처럼 고쳐줘")], ["이 화면처럼 고쳐줘"]),
    ([_t("이 화면처럼 고쳐줘"), _IMG, _IMG], ["이 화면처럼 고쳐줘"]),
    # 블록마다 한 건: 앞 블록이 끼워 넣은 맥락이어도 뒤의 사람 발화가 묻히지 않는다(걸러 내기는 탐지 쪽 is_non_user 가 한다)
    ([_t("<ide_opened_file>a.py</ide_opened_file>"), _t("이 파일 고쳐줘")],
     ["<ide_opened_file>a.py</ide_opened_file>", "이 파일 고쳐줘"]),
    ([_t(""), _t("  \n"), _IMG], []),
    ([{"type": "text"}, {"type": "text", "text": 7}, {"type": "text", "text": None}, "글", 3, None], []),
], ids=["image_then_text", "text_then_images", "two_text_blocks", "blank_text", "odd_blocks"])
def test_array_text_blocks_become_user_msgs(tmp_path, content, want):
    p = tmp_path / "s1.jsonl"
    _w(p, [_user(content)])
    r = parse(p)
    assert _msgs(r) == want and len(r.events) == len(want) and r.unknown == 0

@pytest.mark.parametrize("marker", ["[Request interrupted by user]", "[Request interrupted by user for tool use]"])
def test_interrupt_marker_block_is_not_a_user_msg(tmp_path, marker):
    # CLI 가 적는 중단 표지는 사람 발화가 아니다. 세션마다 같은 글이라 내보내면 반복 지시로 묶인다
    p = tmp_path / "s1.jsonl"
    _w(p, [_user([_t(marker)]), _user([_ERR, _t(marker)]), _user([_t(marker), _t("그건 하지 마")])])
    r = parse(p)
    assert _msgs(r) == ["그건 하지 마"] and [e.kind for e in r.events] == ["tool_error", "user_msg"]

def test_tool_result_only_array_is_unchanged(tmp_path):
    # 도구 결과만 든 배열: user_msg 0건, 오류는 지금처럼 tool_error 1건(도구 이름·서명 포함)
    p = tmp_path / "s1.jsonl"
    _w(p, [_use("t1"), _user([_OK]), _user([_ERR])])
    r = parse(p)
    assert _msgs(r) == [] and [(e.kind, e.tool) for e in r.events] == [("tool_call", "Bash"), ("tool_error", "Bash")]
    err = r.events[-1]
    assert err.text == "Exit code 1: boom" and len(err.error_sig) == 12

def test_text_beside_tool_result_is_user_msg_but_inner_text_is_not(tmp_path):
    # 도구 결과와 한 배열에 든 직접 text 블록도 낸다(블록 순서대로). tool_result 안쪽 글은 사람 발화가 아니다
    p = tmp_path / "s1.jsonl"
    _w(p, [_user([_OK, _t("그 명령 말고 다른 걸로 해")]), _user([_t("먼저 적은 말"), _ERR])])
    r = parse(p)
    assert [(e.kind, e.text) for e in r.events] == [("user_msg", "그 명령 말고 다른 걸로 해"),
                                                    ("user_msg", "먼저 적은 말"), ("tool_error", "Exit code 1: boom")]

@pytest.mark.parametrize("flag", ["isMeta", "isSidechain"])
def test_meta_and_sidechain_array_text_skipped(tmp_path, flag):
    # 문자열 경로와 같은 제외 조건. 도구 오류는 지금처럼 그대로 낸다
    p = tmp_path / "s1.jsonl"
    _w(p, [_user([_t("스킬 본문이나 서브에이전트 지시")], **{flag: True}), _user([_ERR, _t("딸린 글")], **{flag: True})])
    r = parse(p)
    assert _msgs(r) == [] and [e.kind for e in r.events] == ["tool_error"]

# --- 깨진 줄은 조용히 버리지 않고 센다 ---
def _mixed(p, bad, tail=""):
    good = [{**BASE, "type": "user", "message": {"role": "user", "content": "첫째"}},
            {**BASE, "type": "user", "message": {"role": "user", "content": "둘째"}}]
    p.write_text(json.dumps(good[0], ensure_ascii=False) + "\n" + bad + "\n"
                 + json.dumps(good[1], ensure_ascii=False) + "\n" + tail, encoding="utf-8")

def test_malformed_line_counted(tmp_path):
    p = tmp_path / "s1.jsonl"
    _mixed(p, '{"type": "user", "message": ')
    r = parse(p)
    assert [e.text for e in r.events] == ["첫째", "둘째"]
    assert r.malformed == 1 and r.end == p.stat().st_size

def test_non_object_json_line_counted_as_malformed(tmp_path):
    p = tmp_path / "s1.jsonl"
    _mixed(p, "[1, 2]")
    assert parse(p).malformed == 1

def test_unterminated_last_line_not_malformed_nor_consumed(tmp_path):
    p = tmp_path / "s1.jsonl"
    _mixed(p, "{broken", tail='{"type": "user", "mess')
    r = parse(p)
    assert r.malformed == 1                                  # 가운데 깨진 줄만
    assert r.end == p.stat().st_size - len('{"type": "user", "mess')

def test_clean_file_malformed_zero(tmp_path):
    p = tmp_path / "s1.jsonl"
    _w(p, [{**BASE, "type": "user", "message": {"role": "user", "content": "x"}}])
    assert parse(p).malformed == 0
