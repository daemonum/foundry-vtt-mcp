"""Typed, checksum-reviewed gameplay mutations and native roll requests."""

import re
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from foundry_mcp.actor import StrictModel
from foundry_mcp.campaign import DocumentLink, Id, Name
from foundry_mcp.gameplay import ActorUuid, TokenUuid

CombatUUID = Annotated[str, Field(pattern=r"^Combat\.[A-Za-z0-9]{16}$")]
CombatantUUID = Annotated[
    str, Field(pattern=r"^Combat\.[A-Za-z0-9]{16}\.Combatant\.[A-Za-z0-9]{16}$")
]
MessageUUID = Annotated[str, Field(pattern=r"^ChatMessage\.[A-Za-z0-9]{16}$")]
SceneUUID = Annotated[str, Field(pattern=r"^Scene\.[A-Za-z0-9]{16}$")]


def dice_formula(value: str) -> str:
    term = r"(?:[1-9][0-9]?d[1-9][0-9]{0,3}(?:kh1|kl1)?|[0-9]{1,4})"
    if len(value) > 200 or not re.fullmatch(
        term + r"(?:\s*[+-]\s*" + term + r")*", value
    ):
        raise ValueError("Use bounded dice and integers joined by + or -")
    dice = re.findall(r"([1-9][0-9]?)d([1-9][0-9]{0,3})", value)
    if sum(int(n) for n, _ in dice) > 100 or any(int(f) > 1000 for _, f in dice):
        raise ValueError("At most 100 dice with at most 1000 faces are allowed")
    return value


class Publication(StrictModel):
    visibility: Literal["public", "whisper"]
    recipients: list[Id] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def recipients_match(self) -> "Publication":
        if (self.visibility == "whisper") != bool(self.recipients):
            raise ValueError("Whispers require recipients; public messages forbid them")
        if len(set(self.recipients)) != len(self.recipients):
            raise ValueError("Duplicate recipients")
        return self


class ChatPost(StrictModel):
    action: Literal["chat_post"]
    text: str = Field(min_length=1, max_length=8000)
    publication: Publication
    links: list[DocumentLink] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def inert(self) -> "ChatPost":
        if any(t in self.text for t in ("@", "[[", "]]", "<", ">")):
            raise ValueError("Use plain chat text and typed document links")
        return self


class ChatDelete(StrictModel):
    action: Literal["chat_delete"]
    uuid: MessageUUID


class Roll(StrictModel):
    action: Literal["roll"]
    kind: Literal["formula", "skill", "save", "check", "attack", "damage", "healing"]
    formula: str | None = None
    actor_uuid: ActorUuid | None = None
    item_uuid: str | None = None
    activity_id: Id | None = None
    stat: str | None = None
    mode: Literal["normal", "advantage", "disadvantage"] = "normal"
    publication: Publication | None = None

    @model_validator(mode="after")
    def valid_selection(self) -> "Roll":
        if self.kind == "formula":
            if (
                self.formula is None
                or any((self.actor_uuid, self.item_uuid, self.activity_id, self.stat))
                or self.mode != "normal"
            ):
                raise ValueError("Formula rolls require only an explicit formula")
            dice_formula(self.formula)
        else:
            if not self.actor_uuid or self.formula is not None:
                raise ValueError("Actor rolls require an exact Actor, not a formula")
            if self.kind in ("attack", "damage", "healing"):
                if (
                    not self.item_uuid
                    or not self.item_uuid.startswith(self.actor_uuid + ".Item.")
                    or not re.fullmatch(
                        r"[A-Za-z0-9]{16}", self.item_uuid.split(".")[-1]
                    )
                    or not self.activity_id
                    or self.stat is not None
                ):
                    raise ValueError(
                        "Activity rolls require an exact owned Item and activity"
                    )
                if self.kind != "attack" and self.mode != "normal":
                    raise ValueError("Damage/healing do not take advantage")
            else:
                choices = (
                    {
                        "acr",
                        "ani",
                        "arc",
                        "ath",
                        "dec",
                        "his",
                        "ins",
                        "itm",
                        "inv",
                        "med",
                        "nat",
                        "prc",
                        "prf",
                        "per",
                        "rel",
                        "slt",
                        "ste",
                        "sur",
                    }
                    if self.kind == "skill"
                    else {"str", "dex", "con", "int", "wis", "cha"}
                )
                if self.stat not in choices or self.item_uuid or self.activity_id:
                    raise ValueError("Select the exact skill or ability")
        return self


class CombatCreate(StrictModel):
    action: Literal["combat_create"]
    name: Name
    scene_uuid: SceneUUID


class CombatAction(StrictModel):
    action: Literal[
        "combat_select",
        "combat_start",
        "combat_end",
        "next_turn",
        "previous_turn",
        "next_round",
        "previous_round",
    ]
    uuid: CombatUUID


class CombatRound(StrictModel):
    action: Literal["combat_round"]
    uuid: CombatUUID
    round: int = Field(ge=0, le=10000)
    turn: int | None = Field(default=None, ge=0, le=99)


class CombatAdd(StrictModel):
    action: Literal["combat_add"]
    uuid: CombatUUID
    token_uuid: TokenUuid


class CombatantChange(StrictModel):
    action: Literal["combatant_remove", "initiative_set", "initiative_roll", "defeated"]
    uuid: CombatantUUID
    initiative: float | None = Field(
        default=None, ge=-10000, le=10000, allow_inf_nan=False
    )
    defeated: bool | None = None

    @model_validator(mode="after")
    def fields_match(self) -> "CombatantChange":
        if (self.action == "defeated") != (self.defeated is not None):
            raise ValueError("Defeated value belongs only to defeated action")
        if self.action != "initiative_set" and self.initiative is not None:
            raise ValueError("Initiative belongs only to initiative_set")
        return self


class GameplayRequest(StrictModel):
    operation: Annotated[
        ChatPost
        | ChatDelete
        | Roll
        | CombatCreate
        | CombatAction
        | CombatRound
        | CombatAdd
        | CombatantChange,
        Field(discriminator="action"),
    ]


class GameplayPreview(StrictModel):
    request: GameplayRequest
    client_id: str
    world_id: str
    before: dict[str, Any]
    dependencies: dict[str, Any]
    changes: dict[str, Any]
    affected_uuids: list[str]
    warnings: list[str]
    sha256: str


class GameplayResult(StrictModel):
    status: Literal["verified", "partial", "unchanged"]
    verified: bool
    uuid: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    message_uuid: str | None = None
    diagnostics: list[str] = Field(default_factory=list)
