"""Wrapper to run the MCP server with correct sys.path for src layout."""
import sys
import os

# Ensure the src directory is on the path
src_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
if src_dir not in sys.path:
    sys.path.insert(0, src_dir)

from workpulse_mcp.server import main

main()
