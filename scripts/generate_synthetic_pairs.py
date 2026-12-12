"""Generate the reproducible, offline fixture for the coursework experiment."""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

FIELDS = ["label", "split", "origin", "left_person_id", "right_person_id",
          "user_id", "telegram_name", "telegram_username", "telegram_bio",
          "telegram_links", "site_name", "profile_url", "observed_profile_url",
          "observed_username", "account_name", "account_bio", "source", "scenario"]

# Each block includes four same-person, four different-person and two unresolved pairs.
SCENARIOS = [
    ("1", "direct_link"), ("0", "nickname_collision"),
    ("1", "translated_description"), ("0", "shared_name"),
    ("1", "renamed_account"), ("0", "contradictory_projects"),
    ("1", "sparse_confirmed"), ("0", "generic_description"),
    ("unknown", "missing_fields"), ("unknown", "similar_nickname"),
]
PROJECTS = [("Cedar", "forest mapping"), ("Harbor", "tide tables"),
            ("Quartz", "mineral catalog"), ("Nimbus", "weather charts"),
            ("Lumen", "light experiments"), ("Orchid", "plant records"),
            ("Atlas", "route planning"), ("Mosaic", "art archives"),
            ("Reed", "audio editing"), ("Sail", "boat diagrams"),
            ("Amber", "museum inventory"), ("Iris", "image annotation"),
            ("Birch", "seed tracking")]


def generate_rows():
    index = 0
    for split, blocks in (("train", 8), ("validation", 3), ("test", 2)):
        for _ in range(blocks):
            for label, scenario in SCENARIOS:
                index += 1
                project, subject = PROJECTS[(index - 1) // 10]
                key = f"fixture-{index:03d}"
                login = f"study-demo-{index:03d}"
                left_name = f"Demo {project} {index:03d}"
                right_name = left_name
                right_login = login
                bio = f"Maintainer of {project} {key}. I work on {subject}."
                right_bio = f"Maintainer of {project} {key}. Documentation and tests for {subject}."
                links = ""
                if scenario == "direct_link":
                    links = f"https://github.com/{right_login}"
                elif scenario == "nickname_collision":
                    right_name = f"Demo Other {index:03d}"
                    right_bio = "Illustration portfolio and music."
                elif scenario == "translated_description":
                    bio = f"Сопровождаю проект {project} {key}. Документация и тесты."
                    right_bio = f"Maintainer of project {project} {key}. Documentation and tests."
                elif scenario == "shared_name":
                    right_login = f"other-demo-{index:03d}"
                    right_bio = "Ceramics and textile patterns."
                elif scenario == "renamed_account":
                    right_login = f"updated-demo-{index:03d}"
                    links = f"https://github.com/{right_login}"
                elif scenario == "contradictory_projects":
                    right_name = f"Demo Different {index:03d}"
                    right_bio = f"Maintainer of unrelated studio {key}. Motion design."
                elif scenario == "sparse_confirmed":
                    bio = right_bio = ""
                    right_name = ""
                    links = f"https://github.com/{right_login}"
                elif scenario == "generic_description":
                    bio = right_bio = "Python developer. I like technology."
                elif scenario == "missing_fields":
                    bio = right_bio = right_name = ""
                elif scenario == "similar_nickname":
                    bio = right_bio = ""
                    right_login = f"{login}-alt"
                url = f"https://github.com/{right_login}"
                yield dict(zip(FIELDS, [
                    label, split, "synthetic", f"left-{key}",
                    f"left-{key}" if label == "1" else f"right-{key}",
                    str(index), left_name, login, bio, links, "GitHub",
                    url, url, right_login, right_name, right_bio, "synthetic", scenario,
                ], strict=True))


def write_fixture(path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, delimiter=";", lineterminator="\n")
        writer.writeheader()
        writer.writerows(generate_rows())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    write_fixture(parser.parse_args().output)
