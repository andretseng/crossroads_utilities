import json, tempfile, unittest
from pathlib import Path
import tool_gaps as tg


def session(calls, answer="done"):
    lines, t = [], 0
    for i, (cmd, result, why) in enumerate(calls + [("WRITE", "ok", "")]):
        t += 10
        ts = f"2026-12-04T09:{t // 60:02d}:{t % 60:02d}.000Z"
        if cmd == "WRITE":
            tc = {"type": "toolCall", "id": f"c{i}", "name": "write", "arguments": {"path": "/tmp/orca-ops/answer-1.md", "content": answer}}
        else:
            tc = {"type": "toolCall", "id": f"c{i}", "name": "bash", "arguments": {"command": cmd}}
        lines.append({"timestamp": ts, "message": {"role": "assistant", "content": [{"type": "thinking", "thinking": why}, tc], "usage": {"output": 100}}})
        lines.append({"timestamp": ts, "message": {"role": "toolResult", "toolCallId": f"c{i}", "content": [{"type": "text", "text": result}]}})
    f = Path(tempfile.mkdtemp()) / "s.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in lines))
    return f


FF = "python3 /home/andre/utilities/firmware/firmware_facts.py . --build Debug "


class ToolGaps(unittest.TestCase):
    """2026-12-04: find by program where the model does by hand what a tool could do (the analysis Claude did by hand)."""

    def gaps(self, calls, answer="done"):
        return {g["signal"]: g for g in tg.analyse([tg.load(session(calls, answer))])["gaps"]}

    def test_piecewise_code_reading_is_a_candidate_with_the_reason(self):
        g = self.gaps([(FF + f"a.c:{i*60+1}-{i*60+60}", "code", "trace where voltage_sf comes from") for i in range(6)])
        self.assertEqual(g["piecewise"]["calls"], 6)
        self.assertIn("voltage_sf", g["piecewise"]["examples"][0]["why"])

    def test_streak_of_one_tool_with_new_arguments(self):
        g = self.gaps([(f"python3 /home/andre/utilities/firmware/find_name.py . N{i}", "x", "") for i in range(5)])
        self.assertEqual(g["streak"]["calls"], 5)

    def test_model_typed_computation(self):
        g = self.gaps([("python3 -c 'print(110.3/4096)'", "0.0269", "compute sf")])
        self.assertEqual(g["adhoc"]["calls"], 1)

    def test_answer_number_without_tool_is_counted(self):
        r = tg.analyse([tg.load(session([("python3 x.py", "value 105", "")], "OV is 105 V, real 72.6 V."))])
        self.assertEqual(sum(r["unbacked_numbers"].values()), 1)


if __name__ == "__main__":
    unittest.main()
