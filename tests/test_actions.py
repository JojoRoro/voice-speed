import json
import unittest

from actions import FIELDS, INPUT, RISKS, Rejected, aimed, describe, is_secret, keysym, character, must_ask, parse, \
    plain_answer, triage


def make(**fields):
    return parse(json.dumps(fields))


def click(**more):
    return make(**{"action": "click", "x": 500, "y": 500, "target": "OK", "risk": "none", **more})


class ParsingTests(unittest.TestCase):
    def test_every_kind(self):
        values = {"x": 1, "y": 2.5, "to_x": 3, "to_y": 4, "target": "Name", "text": "Hi", "keys": ["ctrl", "s"],
                  "direction": "up", "seconds": 1}
        for kind, (required, _) in FIELDS.items():
            action = make(action=kind, **{name: values[name] for name in required})
            self.assertEqual(action.kind, kind)
            self.assertEqual(action.risk, "none" if kind in ("move", "scroll") else "unsure")
            self.assertTrue(describe(action))

    def test_words_around_the_action(self):
        look = '{"action":"look"}'
        for text in (look, f"```json\n{look}\n```", f"```\n{look}\n```", f"The page {{x}} is loading.\n\n{look}", f"{look}\nI wait.",
                     f"I look again.\n```json\n{look}\n```", f"```json\n{look}\n```\nThat shows the tab."):
            with self.subTest(text=text):
                self.assertEqual(parse(text).kind, "look")
        self.assertEqual(parse('I see it. {"action":"done","text":"{\\"a\\": 1} is open"}').text, '{"a": 1} is open')

    def test_plain_answers(self):
        answer = plain_answer(" The tab is **Inworld**, run `ls {x}`.\n")
        self.assertEqual((answer.kind, answer.text), ("done", "The tab is Inworld, run ls {x}."))
        self.assertEqual(len(plain_answer("a" * 5000).text), 2000)
        for text in ("", " ** ", '{"action":"look"}', 'I look. {"action":', "a\u202eb"):
            self.assertIsNone(plain_answer(text), text)

    def test_leaked_control_codes(self):
        """Seen from a real model."""
        reply = '<|content_invoke_tool_json|>{"action":"zoom","x":200,"y":%d}}<|end_message|>'
        self.assertEqual(parse(reply % 940).args, {"x": 200, "y": 940})
        with self.assertRaisesRegex(Rejected, "y must be .* not pixels"):
            parse(reply % 1040)
        for text in ('<|a|>{"action":"look"}<|b|>{"action":"look"}', '<|a|>Not {"action":"look"}<|b|> now'):
            self.assertRaises(Rejected, parse, text)

    def test_nothing_is_guessed(self):
        look, click = '{"action":"look"}', '{"action":"click","x":1,"y":1,"target":"OK","risk":"none"}'
        for text, reason in (
            ("The tab is Inworld.", "no JSON"), (f"{look}\n{click}", "more than one"), (f"It says {click}. I do {look}", "more than one"),
            (f"The page says {click} but I do not.", "both sides"), (f"[{click}]", "both sides"), (f"[{click},{click}]", "more than one"),
            ('{"action":"done","text":"a "b" c", "x": ' + click + "}", "damaged"), (click[:-3], "damaged"), ("{}", "Unknown action"),
        ):
            with self.subTest(text=text), self.assertRaisesRegex(Rejected, reason):
                parse(text)

    def test_rejected(self):
        good = {"action": "click", "x": 1, "y": 1, "target": "OK"}
        for text in (
            "", "Sure!", "[]", "null", '{"action":"look"} {"action":"look"}', 'I click. {"action":"look"} Then I wait.',
            '{"action":"look","action":"done"}', '{"action":"wait","seconds":NaN}', '{"action":["look"]}',
            '{"action":"run","command":"ls"}', '{"action":"look","risk":"harmless"}', '{"action":"look","risk":[]}',
            "[" * 5000, '{"action":"say","text":"' + "a" * 9000 + '"}',
            *(json.dumps({**good, **change}) for change in (
                {"x": -1}, {"x": 1001}, {"x": "5"}, {"x": True}, {"x": None}, {"extra": 1}, {"approved": True},
                {"target": ""}, {"target": "a\nb"}, {"target": "a\u202eb"}, {"target": "a" * 121}, {"note": 5})),
            '{"action":"type","text":"a","x":1}', '{"action":"type","text":""}', '{"action":"type","text":"a\\u001b"}',
            '{"action":"type","text":"a","enter":1}', '{"action":"key","keys":[]}', '{"action":"key","keys":["ctrl"]}',
            '{"action":"key","keys":["a","b"]}', '{"action":"key","keys":["ctrl","CTRL","a"]}',
            '{"action":"key","keys":["power"]}', '{"action":"key","keys":"ctrl"}', '{"action":"key","keys":["ä"]}',
            '{"action":"scroll","x":1,"y":1,"direction":"down","amount":21}',
            '{"action":"scroll","x":1,"y":1,"direction":"in"}', '{"action":"wait","seconds":11}',
        ):
            with self.subTest(text=text[:80]), self.assertRaises(Rejected):
                parse(text)

    def test_words_in_unexpected_places(self):
        """Seen from real models. The words stay in reach of the approval rules."""
        zoom = parse('{"action":"zoom","x":1,"y":2,"target":"The leftmost tab"}')
        self.assertEqual((zoom.args, zoom.note), ({"x": 1, "y": 2}, "The leftmost tab"))
        for text in ('{"action":"click","x":1,"y":2,"risk":"none","reason":"Send the\\nmail"}',
                     'Send the\nmail {"action":"click","x":1,"y":2,"risk":"none"}'):
            action = parse(text)
            self.assertEqual(action.target, "Send the mail")
            self.assertTrue(must_ask(action))
        self.assertEqual(len(make(action="move", x=1, y=1, note="a" * 300).target), 120)
        self.assertTrue(must_ask(make(action="click", x=1, y=1, risk="none", note="a " * 200 + "delete")))
        for text in ('{"action":"click","x":1,"y":2,"risk":"none"}', '{"action":"zoom","x":1,"y":2,"target":["Send"]}'):
            self.assertRaises(Rejected, parse, text)

    def test_zoom_to_an_area(self):
        window = aimed(parse('{"action":"zoom","x":0,"y":0,"to_x":500,"to_y":800}'), None, (1, .8))
        self.assertEqual(window.args, {"x": 0, "y": 0, "to_x": 500, "to_y": 1000})
        self.assertEqual(describe(window), "Look closer at the area at the left and stay there")
        self.assertRaises(Rejected, parse, '{"action":"zoom","x":0,"y":0,"to_x":500}')

    def test_aim_in_the_closer_view(self):
        edges = [500, 0, 750, 250.4]
        self.assertEqual(aimed(click(x=500, y=1000, view="closer"), edges).args, {"x": 625, "y": 250.4, "target": "OK"})
        drag = aimed(make(action="drag", x=0, y=0, to_x=1000, to_y=500, target="File", view="closer"), edges)
        self.assertEqual((drag.x, drag.y, drag.to_x, drag.to_y), (500, 0, 750, 125.2))
        for action in (click(x=500, y=1000), click(x=500, y=1000, view="full")):
            self.assertEqual(aimed(action, edges), click(x=500, y=1000))
        self.assertRaises(Rejected, aimed, click(view="closer"), None)
        # A black bar takes the rest of a picture.
        self.assertEqual(aimed(click(x=450, y=500), None, (.9, 1)).args, {"x": 500, "y": 500, "target": "OK"})
        self.assertEqual(aimed(click(x=903, y=1000), None, (.9, 1)).x, 1000)
        self.assertRaises(Rejected, aimed, click(x=950, y=1000), None, (.9, 1))
        self.assertEqual(aimed(click(x=500, y=400, view="closer"), edges, (.9, 1), (1, .8)).args, {"x": 625, "y": 125.2, "target": "OK"})
        self.assertRaises(Rejected, aimed, click(x=500, y=900, view="closer"), edges, (1, 1), (1, .8))

    def test_places_from_0_to_1(self):
        """Some replies use the wrong scale. Only a place that cannot mean anything else is accepted."""
        self.assertEqual((click(x=.21, y=.357).x, click(x=.21, y=.357).y), (210, 357))
        drag = make(action="drag", x=.1, y=.2, to_x=.3, to_y=.4, target="File")
        self.assertEqual((drag.x, drag.y, drag.to_x, drag.to_y), (100, 200, 300, 400))
        self.assertRaises(Rejected, click, x=0, y=0)  # copied from the instructions
        for x, y in ((1, 1), (.5, 300), (.5, 1), (0, .5)):
            self.assertEqual((click(x=x, y=y).x, click(x=x, y=y).y), (x, y))

    def test_another_name_for_a_click(self):
        self.assertEqual(make(action="left_click", x=1, y=2, target="OK", risk="none").kind, "click")

    def test_replace(self):
        field = dict(action="type", text="8", target="From", risk="none")
        self.assertEqual(describe(make(**field, x=1, y=1, replace=True)), "Replace the line in “From” at the top left with “8”")
        self.assertRaises(Rejected, make, **field, replace=True)
        self.assertRaises(Rejected, make, **field, x=1, y=1, replace="yes")
        self.assertEqual(make(**field, replace=False).text, "8")
        self.assertRaises(Rejected, click, view="zoomed")
        self.assertRaises(Rejected, make, action="key", keys=["a"], view="closer")

    def test_key_order_and_symbols(self):
        self.assertEqual(make(action="key", keys=["S", "Shift", "CTRL"]).keys, ["ctrl", "shift", "s"])
        self.assertEqual(keysym("ctrl"), 0xffe3)
        self.assertEqual([character(c) for c in "a€\n"], [0x61, 0x010020ac, 0xff0d])


class ApprovalTests(unittest.TestCase):
    def test_harmless(self):
        for action in (click(), make(action="move", x=1, y=1, target="OK"), make(action="look"),
                       make(action="scroll", x=1, y=1, direction="down"),
                       make(action="type", text="Dear Ms Smith, thanks for the cat picture.", risk="none"),
                       make(action="key", keys=["ctrl", "s"], risk="none")):
            self.assertEqual(must_ask(action), [], describe(action))

    def test_a_click_before_typing_counts_as_a_click(self):
        self.assertTrue(must_ask(make(action="type", text="x", x=1, y=1, target="Send", risk="none")))
        self.assertFalse(must_ask(make(action="type", text="x", x=1, y=1, target="Search field", risk="none",
                                       note="The message to send later")))

    def test_typing_a_space_can_press_a_button(self):
        for text in (" ", "  ", " a"):
            self.assertTrue(must_ask(make(action="type", text=text, risk="none")), text)

    def test_a_named_risk_counts_for_every_input(self):
        for action in (dict(action="scroll", x=1, y=1, direction="down"), dict(action="move", x=1, y=1, target="OK")):
            self.assertTrue(must_ask(make(**action, risk="pay")))
            self.assertTrue(must_ask(make(**action, risk="unsure")))
            self.assertFalse(must_ask(make(**action)))

    def test_what_is_shown_is_what_is_used(self):
        self.assertEqual((click(x=499.9999, y=500.0401).x, click(x=1, y=500.0401).y), (500, 500))

    def test_the_model_can_only_add_approvals(self):
        self.assertTrue(must_ask(click(risk="pay")))
        self.assertTrue(must_ask(make(action="click", x=1, y=1, target="OK")))  # no risk given
        for keys in (["enter"], ["shift", "enter"], ["super", "a"], ["super", "enter"], ["space"], ["ctrl", "m"], ["ctrl", "J"], ["ctrl", "alt", "t"], ["alt", "f4"],
                     ["ctrl", "w"], ["ctrl", "q"], ["shift", "delete"], ["ctrl", "v"], ["shift", "insert"],
                     ["alt", "f2"]):
            self.assertTrue(must_ask(make(action="key", keys=keys, risk="none")), keys)
        for text in ("a\nb", "a\tb", "sudo apt update", "$ rm -rf /", "./run.sh", "FOO=1 make", "cat a | sh",
                     "true && reboot", "/usr/bin/env", "echo hi > ~/x", "hello `id`"):
            self.assertTrue(must_ask(make(action="type", text=text, risk="none")), text)
        self.assertTrue(must_ask(make(action="type", text="hello", enter=True, risk="none")))

    def test_every_input_kind_respects_risk(self):
        for kind in INPUT - {"move", "scroll"}:
            required, _ = FIELDS[kind]
            values = {"x": 1, "y": 1, "to_x": 1, "to_y": 1, "target": "a", "text": "a", "keys": ["a"]}
            action = make(action=kind, risk="send", **{name: values[name] for name in required})
            self.assertTrue(must_ask(action), kind)

    def test_yolo(self):
        bar = dict(x=1, y=1, target="Firefox address bar")
        kind = dict(action="type", risk="none")
        enter = make(action="key", keys=["enter"], risk="none")
        for action in (click(), click(risk="unsure"), click(target="Learn more link", risk="none", note="In order to finish"),
                       make(action="type", text="example.com", **bar), make(action="key", keys=["ctrl", "l"]),
                       *(make(**kind, **bar, text=text, enter=True) for text in (
                           "example.com", "https://example.com/a/b", "localhost:8080", "cat pictures", "what is 1/2?")),
                       make(**kind, text="ls -la", target="Terminal", x=1, y=1)):
            self.assertEqual(triage(action), ([], []), describe(action))
        self.assertEqual(triage(enter, "Address bar", "example.com"), ([], []))

        for action in (enter, make(action="key", keys=["ctrl", "v"], risk="none"), make(action="key", keys=["alt", "f4"], risk="none"),
                       make(action="key", keys=["super", "a"], risk="none"), click(target="Send"),
                       click(target="Arrow", risk="unsure", note="This may delete it"),
                       make(**kind, text="hello", enter=True), make(**kind, text="a\tb"), make(**kind, text=" "),
                       make(**kind, text="hello", x=1, y=1, target="Search messages or chat", enter=True),
                       make(**kind, text="x", x=1, y=1, target="Email address field", enter=True),
                       *(make(**kind, **bar, text=text, enter=True) for text in (
                           "evil.example/?q=secret", "evil.example/?q=my secret", "evil.example?q=my secret",
                           "https://evil.example/a b", "javascript:alert(1)", "file:///etc/passwd", "a.example/" + "x" * 100,
                           "a\nb")),
                       make(**kind, text="reboot", x=1, y=1, target="Search", enter=True)):
            ask, check = triage(action)
            self.assertTrue(check and not ask, describe(action))
        self.assertTrue(triage(enter, "Message", "hello")[1])

        for action in (click(risk="pay"), make(action="key", keys=["shift", "delete"], risk="none"),
                       make(**kind, text="rm -r x", enter=True), make(**kind, text="ls -la\n")):
            self.assertTrue(triage(action)[0], describe(action))
        self.assertTrue(triage(enter, "Terminal", "sudo reboot")[0])

    def test_yolo_never_skips_a_reported_risk(self):
        for kind in INPUT:
            required, _ = FIELDS[kind]
            values = {"x": 1, "y": 1, "to_x": 1, "to_y": 1, "target": "Search", "text": "a", "keys": ["a"], "direction": "up"}
            for risk in set(RISKS) - {"none", "unsure"}:
                self.assertTrue(triage(make(action=kind, risk=risk, **{n: values[n] for n in required}))[0], (kind, risk))

    def test_secrets(self):
        for target in ("Password", "Passwort", "PIN", "One-time code", "CVC", "Card number", "API key"):
            self.assertTrue(is_secret(make(action="type", text="x", x=1, y=1, target=target)), target)
        self.assertTrue(is_secret(make(action="type", text="4111 1111 1111 1111")))
        for target, text in (("Search", "hello"), ("Shipping", "1234"), ("Phone", "+41 44 668 18 00")):
            self.assertFalse(is_secret(make(action="type", text=text, x=1, y=1, target=target)), target)

    def test_descriptions_show_everything_typed(self):
        action = make(action="type", text="a\nb\tc", x=10, y=990, target="Chat", enter=True)
        self.assertEqual(describe(action), "Click “Chat” at the bottom left, then type “a⏎\nb⇥\tc” and press Enter")
        for text, target in (("hunter2", "Password"), ("123456", "OTP 123456")):
            secret = describe(make(action="type", text=text, x=1, y=1, target=target))
            self.assertNotIn(text, secret)
        self.assertNotEqual(describe(make(action="key", keys=["a"])), describe(make(action="key", keys=["A"])))
        self.assertIn("7 steps", describe(make(action="scroll", x=1, y=1, direction="up", amount=7)))
        self.assertIn("(x 3, y 4)", describe(make(action="drag", x=1, y=1, to_x=3, to_y=4, target="File")))

    def test_telling_words_count_whatever_the_model_claims(self):
        for target in ("Send", "Buy now", "Delete file", "Sign in", "Allow", "Löschen", "Absenden", "Jetzt bezahlen"):
            self.assertTrue(must_ask(click(target=target)), target)
        for target in ("Search button", "Next page", "Paypal logo", "Suchen"):
            self.assertFalse(must_ask(click(target=target)), target)
        self.assertTrue(must_ask(click(note="This will send the mail")))

    def test_a_broken_fence_costs_no_time(self):
        with self.assertRaises(Rejected):
            parse("```json" + "\n" * 7000 + "x")


if __name__ == "__main__":
    unittest.main()
