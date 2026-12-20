# SPDX-License-Identifier: GPL-3.0-only
"""Run from an x64 VS 2022 developer prompt. Pass an unmodified CDMP checkout.

python -B test_puppets.py <checkout>

Builds the generated queue and slot state only. No game, hook, networking,
external dependencies or installed mods participate in this synthetic test.
"""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

if __package__:
    from . import combat, puppets
else:
    import combat
    import puppets


def _fixture(code):
    def section(first, after):
        start = code.index(first)
        return code[start:code.index(after, start)]

    def function(first):
        return section(first, "\n}") + "\n}\n"

    return "\n".join((
        section("namespace off =", "// Fresh keys"),
        function("bool set_character_no("),
        function("bool is_puppet_key("),
        function("Bytes make_packet("),
        section("struct Pending {", "// ---------------------------------------------------------------- Req"),
        function("bool puppet_remove()"),
        function("void puppet_forget()"),
        function("void enqueue_world_at("),
        function("void puppet_remove_actor("),
        section("bool puppet_spawned() {", "std::optional<proto::Vec3> puppet_position()"),
        section("void puppet_request_reload() {", "// 0.5.112: the removal"),
        section("bool puppet_take_reload_request() {", "\n"),
        "void fill_rope_piece(Bytes&) { delivered = puppet_slot; }",
        function("bool puppet_take_injection("),
        "}  // namespace cdmp::net",
        code[code.index("namespace cdmp::net {\nvoid puppet_select_slot("):],
    ))


def _routing_fixture(code):
    def section(first, after):
        start = code.index(first)
        return code[start:code.index(after, start)]

    # Only the queues, source context and dispatch. The test's apply_hit
    # simply records the current sender. It has no world or actor handlers.
    return "\n".join((
        combat._PLAYER_QUEUES, combat._PLAYER_TAKE,
        section("struct RecentSource", "struct Finishing"),
        section("struct HitHistory", "uint64_t g_no_reaction"),
        section("struct DelayedHit", "}  // namespace"),
        combat._RESET,
        section("void guest_hits_on_event(", "}  // namespace cdmp::net"),
        "void drain() {", combat._DRAIN, "}",
    ))


def main(root):
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        relative = Path("src/mod/net")
        original = {}
        for name in ("remote_puppet.h", "remote_puppet.cpp", "local_capture.cpp", "puppet_minimap.cpp", "menu_pause.cpp", *combat._SHA):
            original[name] = (root / relative / name).read_bytes()
        results = []
        for variant in ("lf", "crlf"):
            dest = work / variant / relative
            dest.mkdir(parents=True)
            for name, data in original.items():
                data = data.replace(b"\r\n", b"\n")
                (dest / name).write_bytes(data if variant == "lf" else data.replace(b"\n", b"\r\n"))
            puppets.apply(work / variant)
            combat.apply(work / variant)
            result = {name: (dest / name).read_bytes() for name in original}
            results.append(result)
            for prepare in (puppets.apply, combat.apply):
                try:
                    prepare(work / variant)
                except ValueError:
                    assert all((dest / name).read_bytes() == data for name, data in result.items())
                else:
                    raise AssertionError("Expected already-transformed sources to be rejected")
        assert results[0] == results[1]
        assert results[0]["local_capture.cpp"].count(b"puppet_is_copy_key(") == 4
        capture = results[0]["local_capture.cpp"].decode()
        generator=Path(__file__).with_name("prepare.py").read_text(encoding="utf-8")
        start=generator.index("    if (player_pair() && kind==proto::RelKind::Relay")
        (work/"look_test.inl").write_text(generator[start:generator.index('"""',start)],encoding="utf-8")
        start=generator.index("    if (player_pair()) {\n        // Native tracking")
        (work/"tracker_test.inl").write_text(generator[start:generator.index('"""',start)],encoding="utf-8")
        start=capture.index("struct PartySwitch {")
        shutil.copyfile(Path(__file__).with_name("party_model.inl"),work/"party_model.inl")
        (work/"switch_test.inl").write_text(capture[start:capture.index("PartySwitch party_switch;",start)],encoding="utf-8")
        start = capture.index("// 4090: taps")
        snippet = capture[start:capture.index("\n    }",start)].replace("GetTickCount64()", "tick")
        (work / "focus_test.inl").write_text(snippet,encoding="utf-8")
        code = results[0]["remote_puppet.cpp"].decode()
        for marker in ("safetyhook::create", "SafetyHookMid ", "SafetyHookInline "):
            assert code.count(marker) == original["remote_puppet.cpp"].count(marker.encode())
        (work / "slot_test.inl").write_bytes(_fixture(code).encode())
        (work / "routing_test.inl").write_bytes(_routing_fixture(results[0]["guest_hits.cpp"].decode()).encode())
        (work / "lf/src/common").mkdir()
        shutil.copyfile(Path(__file__).with_name("mesh.h"), work / "lf/src/common/mesh.h")
        shutil.copyfile(Path(__file__).with_name("exploration.h"), work / "exploration.h")
        shutil.copyfile(Path(__file__).with_name("test_puppets.cpp"), work / "test.cpp")
        subprocess.run(["cl.exe", "/nologo", "/std:c++latest", "/permissive-", "/utf-8", "/EHsc",
                        "/I" + str(work / "lf/src"), "/I" + str(root / "src"), "test.cpp"],
                       check=True, cwd=work, timeout=90)
        subprocess.run([str(work / "test.exe")], cwd=work, check=True, timeout=15)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(strict=True))
