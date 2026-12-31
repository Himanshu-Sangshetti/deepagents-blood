"""`deepagents._models`, answered by Blood. Python reads the model object and calls `init_chat_model`."""

from __future__ import annotations

import logging
from collections.abc import Mapping

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from deepagents import _stubs
from deepagents._blood import call
from deepagents.profiles.provider.provider_profiles import apply_provider_profile

logger = logging.getLogger(__name__)

__getattr__ = _stubs.attribute(__name__)


def resolve_model(model):
    if isinstance(model, BaseChatModel):
        return model
    return init_chat_model(model, **apply_provider_profile(model))


def _string(value):
    return value if isinstance(value, str) else None


def get_model_identifier(model):
    return call("_models.identifier", model_name=_string(getattr(model, "model_name", None)), model=_string(getattr(model, "model", None)))["identifier"]


def get_model_provider(model):
    known = {"module": type(model).__module__, "class_name": type(model).__name__}
    try:
        ls_params = model._get_ls_params()
    except (AttributeError, TypeError, NotImplementedError) as exc:
        known["error"] = str(exc)
    else:
        if not isinstance(ls_params, Mapping):
            known["not_mapping"] = type(ls_params).__name__
        else:
            known["ls_provider"] = _string(ls_params.get("ls_provider"))
    reply = call("_models.provider", **known)
    for entry in reply["logs"]:
        logger.log(logging.getLevelName(entry["level"].upper()), "%s", entry["message"])
    return reply["provider"]


def is_bedrock_model(model):
    if isinstance(model, str):
        return call("_models.is_bedrock_spec", spec=model)
    return call("_models.is_bedrock_built", provider=get_model_provider(model), class_name=type(model).__name__)


def model_matches_spec(model, spec):
    known = {"identifier": get_model_identifier(model), "spec": spec, "module": type(model).__module__, "class_name": type(model).__name__}
    reply = call("_models.matches", **known)
    if "inspect" in reply:
        reply = call("_models.matches", **known, inspected=True, provider=get_model_provider(model))
    if "debug" in reply:
        logger.debug("%s", reply["debug"])
    return reply["matches"]
