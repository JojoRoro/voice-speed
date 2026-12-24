import configparser
import json
import unittest

from tools.check_permissions import check_manifest, check_metadata


APPLICATION = """[Application]
name=org.example.Proof
runtime=org.gnome.Platform/x86_64/50
command=proof
"""
METADATA = APPLICATION + "\n[Context]\nshared=network;\nsockets=wayland;pulseaudio;\n"
ARGS = ["--share=network", "--socket=wayland", "--socket=pulseaudio"]


class PermissionTests(unittest.TestCase):
    def test_expected_access(self):
        check_manifest(json.dumps({"finish-args": ARGS}))
        check_metadata(METADATA + "\n[Extension org.example.Proof.Locale]\ndirectory=share/locale\n")

    def test_reject_manifest_drift(self):
        for args in ([], " ".join(ARGS), ARGS[:2], [*ARGS, "--socket=x11"], [*ARGS, "--filesystem=home"],
                     [*ARGS, ARGS[0]]):
            with self.subTest(args=args), self.assertRaises(ValueError):
                check_manifest(json.dumps({"finish-args": args}))

    def test_reject_ambiguous_manifest(self):
        good = json.dumps(ARGS)
        for text in ('{"finish-args":[], "finish-args":%s}' % good,
                     '{"metadata":"extra.ini", "finish-args":%s}' % good,
                     '{}', '[]', '{'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                check_manifest(text)

    def test_reject_additional_access(self):
        for grant in (
            "shared=ipc;", "filesystems=home;", "devices=dri;",
            "features=devel;", "persistent=.config;", "future-permission=yes",
            "[Session Bus Policy]\norg.freedesktop.Flatpak=talk",
            "[System Bus Policy]\norg.example.Service=talk",
            "[A11y Bus Policy]\norg.example.Service=own",
            "[Policy test]\nkey=value", "[USB Devices]\nenumerable=all;",
            "[Environment]\nDISPLAY=:0",
        ):
            with self.subTest(grant=grant), self.assertRaises((ValueError, configparser.Error)):
                check_metadata(METADATA + grant + "\n")

    def test_reject_other_sockets(self):
        for socket in ("x11", "fallback-x11", "session-bus", "system-bus"):
            with self.subTest(socket=socket), self.assertRaises(ValueError):
                check_metadata(METADATA.replace("wayland;", f"wayland;{socket};"))

    def test_reject_missing_or_ambiguous_metadata(self):
        for text in (APPLICATION, METADATA + "sockets=wayland;pulseaudio;\n",
                     METADATA + "[Context]\nshared=network;\n",
                     METADATA + "[DEFAULT]\nshared=network;\n",
                     METADATA + "[Build]\nversion=1\n [Context]\n shared=network;\n"):
            with self.subTest(text=text), self.assertRaises((ValueError, configparser.Error)):
                check_metadata(text)
