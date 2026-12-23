"""`python -m phaedrus.harness run|labels|agreement`

run        Simulated callers against one or both Talker candidates.
labels     Export turns to hand-label, shuffled, model names removed.
agreement  Compare the Assessor with your labels, per candidate.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from importlib import resources
from pathlib import Path

from loguru import logger
from pydantic_ai.models import infer_model

from phaedrus import assessor, mapbuilder
from phaedrus.config import Settings, get_settings
from phaedrus.core.lesson import LessonMap, validate_map
from phaedrus.harness import labels
from phaedrus.harness.callers import Persona, build_caller, planted_idea
from phaedrus.harness.run import Exchange, Run, report, run_call
from phaedrus.harness.talkers import AnthropicTalker, GroqTalker, TextTalker

RUNS_FILE = "runs.json"


def _slug(topic: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")[:60]


async def _map_for(topic: str, out: Path, settings: Settings) -> LessonMap:
    """Build the topic's map with the real builder, once, and keep it."""
    path = out / "maps" / f"{_slug(topic)}.json"
    if path.exists():
        return LessonMap(**json.loads(path.read_text()))
    agent = mapbuilder.build_map_agent(mapbuilder.builder_model(settings))
    build, fetched = await mapbuilder.build_map(agent, topic=topic, caller_said="")
    lesson_map = validate_map(build.map, fetched)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(lesson_map.model_dump_json(indent=1))
    return lesson_map


def _talkers(which: str, settings: Settings) -> list[TextTalker]:
    haiku = AnthropicTalker(
        api_key=settings.anthropic_api_key,
        model=settings.talker_model,
        max_tokens=settings.talker_max_tokens,
    )
    groq = GroqTalker(
        api_key=settings.groq_api_key,
        model=settings.groq_talker_model,
        max_tokens=settings.talker_max_tokens,
    )
    return {"haiku": [haiku], "groq": [groq], "both": [haiku, groq]}[which]


async def _run(args: argparse.Namespace) -> None:
    settings = get_settings()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    if args.topics:
        topics = Path(args.topics).read_text().splitlines()
    else:
        topics = resources.files("phaedrus.harness").joinpath("topics.txt").read_text().splitlines()
    topics = [t.strip() for t in topics if t.strip()][: args.max_topics]

    grader = assessor.build_assessor(assessor.assessor_model(settings))
    second = (
        assessor.build_assessor(infer_model(args.second_grader)) if args.second_grader else None
    )
    caller_model = mapbuilder.AnthropicModel(
        settings.harness_caller_model,
        provider=mapbuilder.AnthropicProvider(api_key=settings.anthropic_api_key),
    )
    limit = asyncio.Semaphore(args.parallel)

    async def one(talker_model: TextTalker, lesson_map: LessonMap, persona: Persona) -> Run | None:
        idea = planted_idea(lesson_map)
        sim = build_caller(caller_model, persona, idea)

        async def caller(said):
            spoken = "\n".join(f"{who.upper()}: {text}" for who, text in said)
            return (await sim.run(f"The call so far:\n{spoken}\n\nYour next turn.")).output

        async def grade(said, target_id, latest):
            return await assessor.assess(grader, lesson_map, said[-12:], target_id, latest)

        async def second_grade(said, target_id, latest):
            return await assessor.assess(second, lesson_map, said[-12:], target_id, latest)

        async with limit:
            try:
                return await run_call(
                    talker_model=talker_model,
                    grade=grade,
                    second_grade=second_grade if second else None,
                    caller=caller,
                    lesson_map=lesson_map,
                    persona=persona,
                    planted_idea_id=idea.id,
                )
            except Exception:
                logger.exception(
                    "run failed: {} / {} / {}", talker_model.name, persona, lesson_map.topic
                )
                return None

    maps = []
    for topic in topics:
        try:
            maps.append(await _map_for(topic, out, settings))
        except Exception:
            logger.exception("no map for {!r}; skipping it", topic)

    # Same maps, topics and simulated callers for each candidate. Each pair is run
    # several times, because one run is noise.
    jobs = [
        one(talker_model, lesson_map, persona)
        for talker_model in _talkers(args.talker, settings)
        for lesson_map in maps
        for persona in Persona
        for _ in range(args.runs)
    ]
    finished = await asyncio.gather(*jobs)
    runs = [r for r in finished if r]
    (out / RUNS_FILE).write_text(json.dumps([r.to_json() for r in runs], indent=1))
    text = (
        f"{len(maps)} topics, {len(Persona)} simulated callers, {args.runs} runs each. "
        f"{len(finished) - len(runs)} of {len(finished)} runs failed and are not counted.\n\n"
        + report(runs)
    )
    (out / "report.md").write_text(text)
    print(text)


def load_runs(out: Path) -> list[Run]:
    runs = []
    for raw in json.loads((out / RUNS_FILE).read_text()):
        exchanges = [Exchange(**e) for e in raw.pop("exchanges")]
        runs.append(Run(**raw, exchanges=exchanges))
    return runs


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m phaedrus.harness", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="run the simulated callers")
    run.add_argument("--talker", choices=["haiku", "groq", "both"], default="haiku")
    run.add_argument("--topics", help="a file with one topic per line (default: ten built in)")
    run.add_argument("--max-topics", type=int, default=10)
    run.add_argument("--runs", type=int, default=3, help="runs per caller and topic pair")
    run.add_argument("--parallel", type=int, default=4)
    run.add_argument("--out", default="harness_out")
    run.add_argument(
        "--second-grader",
        help="a Pydantic AI model name from a company that made neither candidate, "
        "to grade every turn a second time",
    )

    for name, text in [
        ("labels", "export turns to hand-label"),
        ("agreement", "score your labels"),
    ]:
        command = commands.add_parser(name, help=text)
        command.add_argument("--out", default="harness_out")
    commands.choices["labels"].add_argument("--count", type=int, default=60)

    args = parser.parse_args()
    if args.command == "run":
        asyncio.run(_run(args))
    elif args.command == "labels":
        count = labels.export(load_runs(Path(args.out)), Path(args.out), total=args.count)
        print(
            f"Wrote {count} turns to {args.out}/labels.csv. Fill in your_label with one of: "
            + ", ".join(labels.STATES)
            + f". Keep {args.out}/labels_key.json closed until done."
        )
    else:
        print(labels.agreement(Path(args.out)))


if __name__ == "__main__":
    main()
