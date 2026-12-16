"""Replay selected observations from public job 152918014862."""
import unittest

from verify_clone_log import verify


OBS = """cold preparation seconds 237
clone 1 CRE running
clone 1 middleware ready in 139 seconds
clone 1 verified mirror
serial present True serial matches True
UUID field present False
QMP UUID matched
guest UUID matches assigned False
clone 1 base unchanged, elapsed 149 seconds
allocated bytes 193691648
clone 2 CRE running
clone 2 middleware ready in 118 seconds
clone 2 verified mirror
serial present True serial matches True
UUID field present False
QMP UUID matched
guest UUID matches assigned False
assigned distinct True
serial distinct True
reported distinct False
pool distinct True
cert distinct True
pair evidence {'pair_verified': True, 'guest_uuid_verified': False, 'export_authorized': False}
clone 2 base unchanged, elapsed 127 seconds
allocated bytes 193302528
VM directory absent
All three processes absent""".splitlines()


class CloneLogTests(unittest.TestCase):
    def test_failed_stage_before_retirement(self):
        for stage in ("installed-middleware", "data-pool", "installer-install",
                      "installed-boot", "boot", "installer-rpc"):
            with self.subTest(stage=stage), self.assertRaises(ValueError):
                verify(OBS[:-2] + ["2026-12-16T00:00:00Z failed stage " + stage] + OBS[-2:])

    def test_uuid_coverage(self):
        for first, second in ((False, False), (False, True), (True, False), (True, True)):
            lines = OBS.copy()
            flags = iter((first, second))
            complete = first and second
            for i, line in enumerate(lines):
                if line.startswith("UUID field present"):
                    present = next(flags)
                    lines[i] = f"UUID field present {present}"
                    lines[i + 2] = f"guest UUID matches assigned {present}"
                elif line.startswith("reported distinct"):
                    lines[i] = f"reported distinct {complete}"
                elif line.startswith("pair evidence"):
                    lines[i] = line.replace("'guest_uuid_verified': False",
                                            f"'guest_uuid_verified': {complete}")
            with self.subTest(first=first, second=second):
                result = verify(lines)
                self.assertEqual(result["guest_uuid_verified"], complete)
                self.assertFalse(result["export_authorized"])

    def test_replay(self):
        for prefix in ("", "2026-12-15T21:00:00.0000000Z "):
            result = verify([prefix + line for line in OBS])
            self.assertEqual(result["warm_seconds"], [139, 118])
            self.assertFalse(result["guest_uuid_verified"])
            self.assertFalse(result["export_authorized"])

    def test_observation_spacing(self):
        stamp = "  2026-12-16T00:00:00Z "
        self.assertEqual(verify([stamp + line for line in OBS]), verify(OBS))
        for extra in (stamp + "cert distinct False", "cert  distinct False",
                      "pool\tdistinct False", "VM  directory absent"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                verify(OBS + [extra])
        with self.assertRaises(ValueError):
            verify([line.replace("cert distinct", "cert  distinct") for line in OBS])

    def test_missing_or_duplicate(self):
        for i in range(len(OBS)):
            for count in (0, 2):
                with self.subTest(index=i, count=count), self.assertRaises(ValueError):
                    verify(OBS[:i] + [OBS[i]] * count + OBS[i+1:])

    def test_contradictions(self):
        for old, new in (("cert distinct True", "cert distinct False"),
                         ("'export_authorized': False", "'export_authorized': True"),
                         ("139 seconds", "999 seconds"),
                         ("reported distinct False", "reported distinct True")):
            with self.subTest(field=old), self.assertRaises(ValueError):
                verify([line.replace(old, new) for line in OBS])

    def test_unexpected_slot(self):
        for extra in ("clone 3 CRE running", "  clone 1 verified mirror", "clone 01 CRE running"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                verify(OBS + [extra])


if __name__ == "__main__":
    unittest.main()
