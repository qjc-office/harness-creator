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

# --- call-started: 도구 호출 시작 표지. 같은 호출이 assistant tool_use 로도 남는다 ---
def _started(tid="t1", name="Bash", inp=None, **extra):
    return {**_SID, "type": "call-started", "timestamp": "2026-12-01T00:00:01Z", "toolUseId": tid, "name": name,
            "input": {"command": "pytest -q"} if inp is None else inp, "promptUuid": "p1", "lastRowUuid": "r1", **extra}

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

def test_call_started_alone_becomes_tool_call(tmp_path):
    p = tmp_path / "s1.jsonl"
    _w(p, [_started("t7", "Read", {"file_path": "/w/a.py"}), _use("t8")])
    r = parse(p)
    assert r.unknown == 0 and sorted(_calls(r)) == [("Bash", "pytest -q"), ("Read", "/w/a.py")]
    ev = [e for e in r.events if e.tool == "Read"][0]
    assert (ev.surface, ev.session_id, ev.ts) == ("claude", "s1", "2026-12-01T00:00:01Z")

def test_call_started_repeated_id_emitted_once(tmp_path):
    p = tmp_path / "s1.jsonl"
    _w(p, [_started("t7"), _started("t7")])
    assert _calls(parse(p)) == [("Bash", "pytest -q")]

def test_call_started_names_tool_for_later_error(tmp_path):
    # assistant 레코드가 이번에 읽은 범위에 없어도 오류에 도구 이름이 붙는다
    p = tmp_path / "s1.jsonl"
    _w(p, [_started("t7"),
           {**BASE, "type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t7", "is_error": True,
                                                            "content": "Exit code 127: command not found"}]}}])
    err = [e for e in parse(p).events if e.kind == "tool_error"]
    assert len(err) == 1 and err[0].tool == "Bash"

def test_call_started_does_not_rename_assistant_tool(tmp_path):
    p = tmp_path / "s1.jsonl"
    _w(p, [_use("t1", "Bash"), _started("t1", "Other"),
           {**BASE, "type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True,
                                                            "content": "boom"}]}}])
    r = parse(p)
    assert [e.tool for e in r.events if e.kind == "tool_error"] == ["Bash"] and _calls(r) == [("Bash", "pytest -q")]

@pytest.mark.parametrize("rec", [
    _started(None), _started(""), _started(7), _started(["t1"]),        # id 가 없거나 문자열이 아님: 겹침을 못 가린다
    _started("t7", None), _started("t7", ""), _started("t7", {"n": 1}),  # 이름이 없거나 문자열이 아님
], ids=["id_none", "id_empty", "id_int", "id_list", "name_none", "name_empty", "name_dict"])
def test_call_started_without_usable_id_or_name_counts_as_unknown(tmp_path, rec):
    # 이름은 같아도 읽을 수 없는 꼴이면 조용히 버리지 않고 모르는 레코드로 센다(형식이 바뀌면 비율 경고로 드러난다)
    p = tmp_path / "s1.jsonl"
    _w(p, [rec, _use("t9")])
    r = parse(p)
    assert (r.records, r.unknown) == (2, 1) and _calls(r) == [("Bash", "pytest -q")]

@pytest.mark.parametrize("inp", ["pytest -q", ["a"], 3, None, {}], ids=["str", "list", "int", "missing", "empty"])
def test_call_started_odd_input_does_not_break_the_file(tmp_path, inp):
    p = tmp_path / "s1.jsonl"
    rec = _started("t7", "Bash", {})
    if inp is None:
        del rec["input"]
    else:
        rec["input"] = inp
    _w(p, [rec, {**BASE, "type": "user", "message": {"role": "user", "content": "다음"}}])
    r = parse(p)
    assert r.unknown == 0 and _calls(r) == [("Bash", "")] and [e.text for e in r.events if e.kind == "user_msg"] == ["다음"]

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
