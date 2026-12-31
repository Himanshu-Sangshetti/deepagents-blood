"""Utility functions for converting ACP content blocks to LangChain formats. Answered by libs/acp/src/utils.blood."""

from __future__ import annotations

from typing import TYPE_CHECKING

import libshim

if TYPE_CHECKING:
    from acp.schema import (
        AudioContentBlock,
        EmbeddedResourceContentBlock,
        ImageContentBlock,
        ResourceContentBlock,
        TextContentBlock,
    )

rpc = libshim.rpc(__name__)
__getattr__ = libshim.attribute(__name__)


def convert_text_block_to_content_blocks(block: TextContentBlock) -> list[dict[str, str]]:
    return rpc("convert_text_block_to_content_blocks", text=block.text)


def convert_image_block_to_content_blocks(block: ImageContentBlock) -> list[dict[str, object]]:
    return rpc("convert_image_block_to_content_blocks", mime_type=block.mime_type, data=block.data)


def convert_audio_block_to_content_blocks(block: AudioContentBlock) -> list[dict[str, str]]:
    return rpc("convert_audio_block_to_content_blocks")


def convert_resource_block_to_content_blocks(block: ResourceContentBlock, *, root_dir: str) -> list[dict[str, str]]:
    return rpc(
        "convert_resource_block_to_content_blocks",
        name=block.name,
        uri=block.uri,
        description=block.description,
        mime_type=block.mime_type,
        root_dir=root_dir,
    )


def convert_embedded_resource_block_to_content_blocks(block: EmbeddedResourceContentBlock) -> list[dict[str, str]]:
    # The attributes the resource has: which of them it has is what Blood decides on.
    resource = {key: getattr(block.resource, key) for key in ("text", "blob", "mime_type") if hasattr(block.resource, key)}
    return rpc("convert_embedded_resource_block_to_content_blocks", resource=resource)
