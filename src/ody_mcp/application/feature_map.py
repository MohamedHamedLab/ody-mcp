"""Read a saved feature journey and resolve progress from its delivery records."""

from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError, model_validator

from ..store import ProjectStore
from .delivery_stories import DeliveryStory, get_native_delivery_story
from .markdown_delivery import MarkdownDelivery, MarkdownStory, read_markdown_delivery
from .native_delivery import NativeDeliveryError

StepNumber = Annotated[int, Field(ge=1, le=99)]


class MarkdownLink(BaseModel):
    kind: Literal["markdown"]
    story: str
    checkpoint: StepNumber | None = None


class NativeLink(BaseModel):
    kind: Literal["native"]
    story: UUID
    checkpoint: str | None = None


WorkLink = Annotated[MarkdownLink | NativeLink, Field(discriminator="kind")]


class EngineeringLayers(BaseModel):
    database: str = Field(default="", max_length=500)
    backend: str = Field(default="", max_length=500)
    frontend: str = Field(default="", max_length=500)


class JourneyStep(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9-]+$", max_length=80)
    action: str = Field(min_length=1, max_length=240)
    expected: str = Field(min_length=1, max_length=500)
    proof: str = Field(min_length=1, max_length=4_000)
    work: list[WorkLink] = Field(default_factory=list, max_length=20)
    engineering: EngineeringLayers = Field(default_factory=EngineeringLayers)
    later: str = Field(default="", max_length=500)


class FeaturePlan(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    outcome: str = Field(min_length=1, max_length=500)
    steps: list[JourneyStep] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def unique_step_ids(self) -> "FeaturePlan":
        if len({step.id for step in self.steps}) != len(self.steps):
            raise ValueError("Each journey step must have a unique ID.")
        return self


class LinkedWork(BaseModel):
    title: str
    status: str
    story_path: str | None = None
    checkpoint_path: str | None = None
    builds_on: str = ""
    story_id: UUID | None = None
    built_summary: str = ""
    how_summary: str = ""
    verified_commit: str = ""


class ResolvedStep(JourneyStep):
    linked_work: list[LinkedWork]


class FeatureMap(BaseModel):
    milestone: str
    title: str
    outcome: str
    steps: list[ResolvedStep]


class DeliveryWithFeatureMaps(MarkdownDelivery):
    feature_maps: list[FeatureMap]
    feature_map_errors: list[str]


def _markdown_work(entry: MarkdownStory, number: int | None) -> LinkedWork:
    story_path = entry.story.path
    if number is None:
        return LinkedWork(
            title=entry.story.title,
            status=entry.story.status,
            story_path=story_path,
            builds_on=entry.story.builds_on,
        )
    for item in entry.checkpoints:
        if Path(item.path).name.startswith(f"{number:02d}-"):
            return LinkedWork(
                title=item.title,
                status=item.status,
                story_path=story_path,
                checkpoint_path=item.path,
                builds_on=item.builds_on,
                built_summary=item.built_summary,
                how_summary=item.how_summary,
                verified_commit=item.verified_commit,
            )
    for outline in entry.outlines:
        if outline.number == number:
            return LinkedWork(
                title=outline.title,
                status="Outline",
                story_path=story_path,
                builds_on=entry.story.builds_on,
            )
    return LinkedWork(
        title=f"Checkpoint {number:02d}",
        status="Linked checkpoint unavailable",
        story_path=story_path,
    )


def _native_work(story: DeliveryStory, checkpoint: str | None) -> LinkedWork:
    if checkpoint is None:
        return LinkedWork(title=story.plan.title, status=story.status, story_id=story.id)
    for step in story.checkpoints:
        if step.title == checkpoint:
            return LinkedWork(title=step.title, status=step.status, story_id=story.id)
    return LinkedWork(
        title=checkpoint,
        status="Linked checkpoint unavailable",
        story_id=story.id,
    )


def read_delivery_with_feature_maps(
    project: Path, store: ProjectStore, milestone: str | None = None
) -> DeliveryWithFeatureMaps:
    project = project.resolve()
    delivery = read_markdown_delivery(project)
    stories = {entry.story.path: entry for entry in delivery.stories}
    native: dict[UUID, DeliveryStory | None] = {}

    def resolve(link: WorkLink) -> LinkedWork:
        if isinstance(link, MarkdownLink):
            if entry := stories.get(link.story):
                return _markdown_work(entry, link.checkpoint)
            return LinkedWork(title=link.story, status="Linked story unavailable")
        if link.story not in native:
            try:
                native[link.story] = get_native_delivery_story(store, link.story)
            except NativeDeliveryError:
                native[link.story] = None
        if story := native[link.story]:
            return _native_work(story, link.checkpoint)
        return LinkedWork(title=str(link.story), status="Linked story unavailable")

    maps, errors = [], []
    for path in sorted((project / "delivery").glob("*/FEATURE-MAP.json")):
        name = path.parent.name
        if milestone is not None and name != milestone:
            continue
        if path.resolve() != path or not path.is_file():
            continue
        try:
            with path.open("rb") as source:
                document = source.read(64_001)
            if len(document) > 64_000:
                raise ValueError("Feature map exceeds 64 KB.")
            plan = FeaturePlan.model_validate_json(document)
        except ValidationError as error:
            field = ".".join(str(part) for part in error.errors()[0]["loc"])
            message = error.errors()[0]["msg"]
            errors.append(f"{name}/FEATURE-MAP.json · {field or 'document'} · {message}")
            continue
        except (OSError, ValueError):
            errors.append(f"{name}/FEATURE-MAP.json is unreadable or invalid.")
            continue
        maps.append(
            FeatureMap(
                milestone=name,
                title=plan.title,
                outcome=plan.outcome,
                steps=[
                    ResolvedStep(
                        **step.model_dump(), linked_work=[resolve(link) for link in step.work]
                    )
                    for step in plan.steps
                ],
            )
        )

    return DeliveryWithFeatureMaps(
        progress=delivery.progress,
        stories=[
            entry for entry in delivery.stories if milestone is None or entry.milestone == milestone
        ],
        feature_maps=maps,
        feature_map_errors=errors,
    )
