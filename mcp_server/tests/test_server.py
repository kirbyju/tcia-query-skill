from __future__ import annotations

import unittest
from pathlib import Path

from mcp import Client

from mcp_server.tcia_query_mcp.server import (
    LEGACY_MCP_TOOL_NAMES,
    PUBLIC_V2_TOOL_NAMES,
    mcp,
)


class McpToolSurfaceTests(unittest.IsolatedAsyncioTestCase):
    def test_client_reference_documents_the_complete_public_tool_surface(self) -> None:
        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
        self.assertIn(
            f"contains these {len(PUBLIC_V2_TOOL_NAMES)} supported tools",
            readme,
        )
        for name in PUBLIC_V2_TOOL_NAMES:
            with self.subTest(tool=name):
                self.assertIn(f"`{name}`", readme)

    async def test_default_surface_advertises_only_supported_v2_tools(self) -> None:
        tools = await mcp.list_tools()
        names = tuple(tool.name for tool in tools)

        self.assertEqual(names, PUBLIC_V2_TOOL_NAMES)
        self.assertTrue(set(names).isdisjoint(LEGACY_MCP_TOOL_NAMES))

    async def test_participant_tools_advertise_data_facets_and_geometry(self) -> None:
        tools = {tool.name: tool for tool in await mcp.list_tools()}
        search_properties = tools["search_participants"].input_schema["properties"]
        asset_properties = tools["get_participant_assets"].input_schema["properties"]
        for name in (
            "data_categories",
            "data_types",
            "file_formats",
            "geometry_statuses",
        ):
            self.assertIn(name, search_properties)
            self.assertIn(name, asset_properties)
        public_properties = tools["find_public_non_dicom_assets"].input_schema["properties"]
        self.assertIn("modalities", public_properties)
        self.assertIn("geometry_statuses", public_properties)

    async def test_public_tools_advertise_safe_structured_contracts(self) -> None:
        tools = await mcp.list_tools()
        for tool in tools:
            with self.subTest(tool=tool.name):
                self.assertTrue(tool.annotations.read_only_hint)
                self.assertFalse(tool.annotations.destructive_hint)
                self.assertTrue(tool.annotations.idempotent_hint)
                external = tool.name == "get_participant_download_plan"
                self.assertEqual(tool.annotations.open_world_hint, external)
                self.assertEqual(tool.meta["snapshot_local"], not external)
                self.assertIsNotNone(tool.output_schema)
                self.assertNotIn("include_hidden", tool.input_schema.get("properties", {}))

        by_name = {tool.name: tool for tool in tools}
        for name in (
            "search_datasets",
            "search_participants",
            "get_current_downloads",
            "get_participant_assets",
            "find_public_non_dicom_assets",
            "get_dataset_v1_releases",
            "search_datacite_dois",
            "search_verified_publications",
        ):
            self.assertIn("cursor", by_name[name].input_schema["properties"])

    async def test_modern_and_legacy_protocol_modes_are_supported(self) -> None:
        async with Client(mcp) as client:
            self.assertEqual(client.protocol_version, "2026-07-28")

        async with Client(mcp, mode="legacy") as client:
            self.assertEqual(client.protocol_version, "2025-11-25")


if __name__ == "__main__":
    unittest.main()
