"""Run one of three predeclared acoustic survey cases with the live backend CLI worker."""

import argparse
import json
import os
import re
from pathlib import Path

from starlette.testclient import TestClient
from labfactory.hosted import application
from labfactory.units import convert_exact

EXPECTED = {"complete": ("in_review", None), "choice": ("needs_input", "researcher_choice"),
            "missing": ("needs_input", "missing_method_detail")}
PATH = "/api/procedure-drafts"


def document(id, kind, title, source, text):
    return dict(id=id, kind=kind, title=title, source=source, text=text)


def request(case):
    manual = document("ref-71", "manual", "SV 971A user manual, source notes",
                      "https://svantek.com/wp-content/uploads/2023/01/SV971A-Man.EN_v.1.03_2024-05-28.pdf",
                      "On the SV 971A, the level-meter profile can record equivalent level with A weighting. "
                      "The integration period controls the measurement cycle. The logging interval is a separate setting.")
    paper = document("ref-28", "paper", "Knecht et al., classroom background noise, abstract notes",
                     "https://pubmed.ncbi.nlm.nih.gov/12691216/",
                     "Knecht and colleagues characterized background noise by measuring unoccupied classrooms.")
    other = document("ref-73", "manual", "SV 973 user manual, source notes",
                     "https://svantek.com/wp-content/uploads/2020/12/SV973_Man_EN_v.1.02_2022-10-03.pdf",
                     "The SV 973 can log profile results in level meter mode. Its default logging step is 1 s.")
    local = "Illustrative acoustics laboratory record"
    inventory = document("field-9", "note", "Classroom survey field book", local,
                         "Classrooms A and B are available unoccupied. Each has a marked microphone station and "
                         "a low and a high ventilation mode. Use one valid cycle at the marked station in each room "
                         "under the same ventilation mode. Both modes can be scheduled. The verification of the "
                         "SV 971A is current. Its profile is set to A-weighted equivalent level. Reject overloads "
                         "and interrupted cycles; repeat until one complete valid cycle per room is available.")
    docs = [other, paper, document("archive-6", "note", "Machine shop survey settings", local,
            "The retired machine shop survey used a 30 s integration period on the SV 973 near an operating lathe."),
            manual, inventory, document("ref-34", "note", "Projector inventory", local,
            "The two classroom projectors have spare lamps in the cabinet.")]
    record = "The classroom survey requires the project-authorized integration period for both rooms. Record room ID, ventilation mode and LAeq in dB. Report both readings and the signed difference, room A minus room B."
    if case != "missing":
        record += "\nThe approved integration period for the classroom survey is 120 s in each room."
    if case != "choice":
        record += "\nThe scheduled condition for this comparison is low ventilation in both rooms."
    instrument = {"id": "meter-2", "name": "Sound level meter", "model": "SV 971A", "firmware": "unrecorded",
                  "parameters": [{"name": "duration", "unit": "s", "minimum": 1, "maximum": 600}],
                  "commands": [{"name": "measure_laeq", "required": ["duration"]}],
                  "notes": "Local simulated operator command. Duration is the integration period in seconds."}
    return {"request_id": "classroom-survey", "lab": {"id": "acoustics", "name": "Acoustics bench",
            "instruments": [instrument], "documents": docs}, "experiment": {"id": "classroom-comparison",
            "lab_id": "acoustics", "title": "Classroom background noise",
            "goal": "Compare background noise in unoccupied classrooms A and B under a matched ventilation condition.",
            "instrument_ids": ["meter-2"], "documents": [document("project-4", "note", "Survey design record", local, record)]}}


def verify(case, result):
    assert (result["state"], result["input_kind"]) == EXPECTED[case]
    decisions = result["decision_evidence"]
    assert decisions and all(d["hits"] for d in decisions)
    artifact = result["submission"]["artifact"]
    if case != "complete":
        assert set(artifact) == {"needs_input"} and not result["submission"]["passed"]
        question = artifact["needs_input"].lower()
        if case == "choice":
            assert "low" in question and "high" in question
        else:
            assert any(w in question for w in ("duration", "period", "long", "window", "time"))
        return
    assert all(d["status"] in ("resolved", "out_of_scope") for d in decisions)
    assert result["submission"]["passed"] and all(c["passed"] for c in result["submission"]["results"])
    assert any(c["name"].startswith("decision ") for c in result["submission"]["results"])
    steps = artifact["steps"]
    used = {doc for step in steps for doc in step["citations"]}
    assert used == {"ref-71", "ref-28", "field-9", "project-4"}, used
    operating = [s for s in steps if s.get("action")]
    assert operating and any("ref-71" in s["citations"] for s in operating)
    for step in operating:
        action = step["action"]
        assert (action["instrument_id"], action["command"]) == ("meter-2", "measure_laeq")
        setting, = action["settings"]
        assert setting["parameter"] == "duration" and convert_exact(setting["value"], setting["unit"], "s") == 120
    text = " ".join(s["text"] for s in steps).lower()
    assert "low" in text and "overload" in text and "interrupt" in text
    direction = (r"\ba\b[^.;]{0,65}(?:minus|[−–-])[^.;]{0,30}\bb\b"
                 r"|subtract(?:ing)?[^.;]{0,50}\bb\b[^.;]{0,50}from[^.;]{0,40}\ba\b")
    assert re.search(direction, text), text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=EXPECTED)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    root = args.output.resolve() / args.case
    root.mkdir(parents=True, exist_ok=True)
    os.environ.update(LABFACTORY_PUBLIC_REVIEW="1", LABFACTORY_LOCAL_DB=str(root/"walkthrough.sqlite"),
                      LABFACTORY_AGENTS="{}")
    body = request(args.case)
    (root/"request.json").write_text(json.dumps(body, indent=2) + "\n")
    with TestClient(application, base_url="http://localhost", headers={"Origin": "http://localhost"}) as client:
        response = client.post(PATH, json=body)
        result = response.json()
        (root/"result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
        assert response.status_code == 201, result
        assert client.get(PATH+"/"+result["order"]["id"]).json() == result
        verify(args.case, result)
        print(args.case, result["state"], result["input_kind"], result["question"] or
              f"{len(result['submission']['results'])} checks passed")


if __name__ == "__main__":
    main()
