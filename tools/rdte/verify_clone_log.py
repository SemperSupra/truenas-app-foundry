"""Verify the sanitized observations in a completed clone job log on stdin."""
import json
import re
import sys


def verify(lines):
    pattern = r"^(?:failed stage|clone \S+\s|cold preparation|serial present|UUID field|QMP UUID|guest UUID|allocated bytes|(?:serial|assigned|pool|cert|reported) distinct|VM directory absent|All three processes absent|pair evidence)"
    records = [re.sub(r"^\S+Z ", "", line.strip()).lstrip() for line in lines]
    # Normalize spacing for detection only. Keep the original payload for take().
    records = [line for line in records if re.match(pattern, " ".join(line.split()))]

    def take(expression):
        if not records:
            raise ValueError("missing observation")
        match = re.fullmatch(expression, records.pop(0))
        if not match:
            raise ValueError("unexpected evidence sequence")
        return match.groups()

    prep = int(take(r"cold preparation seconds (\d+)")[0])
    warm, sizes, present = [], [], []
    for slot in (1, 2):
        take(f"clone {slot} CRE running")
        warm.append(int(take(rf"clone {slot} middleware ready in (\d+) seconds")[0]))
        take(f"clone {slot} verified mirror")
        take("serial present True serial matches True")
        flag = take("UUID field present (True|False)")[0]
        present.append(flag == "True")
        take("QMP UUID matched")
        take("guest UUID matches assigned " + flag)
        if slot == 2:
            for field in ("assigned", "serial", "reported", "pool", "cert"):
                take(field + " distinct " + str(field != "reported" or all(present)))
            take(re.escape("pair evidence " + str(dict(pair_verified=True,
                 guest_uuid_verified=all(present), export_authorized=False))))
        elapsed = int(take(rf"clone {slot} base unchanged, elapsed (\d+) seconds")[0])
        if not 0 < warm[-1] <= elapsed:
            raise ValueError("invalid timing")
        sizes.append(int(take(r"allocated bytes (\d+)")[0]))
    take("VM directory absent")
    take("All three processes absent")
    if records or min(sizes) <= 0 or prep <= 0:
        raise ValueError("unexpected measurements")
    return dict(prep_seconds=prep, warm_seconds=warm, allocated_bytes=sizes,
                guest_uuid_verified=all(present), export_authorized=False)


if __name__ == "__main__":
    print(json.dumps(verify(sys.stdin)))
