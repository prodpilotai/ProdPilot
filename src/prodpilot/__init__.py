"""ProdPilot: a layered MCP-based system for automated production readiness.

An MCP server that audits a web project, repairs it and deploys it.
"""

# The single source of the version. pyproject.toml reads it through hatchling,
# the release workflow checks the tag against it, and a test holds the GitHub
# Action's default version to it.
__version__ = "2.0.0"

__all__ = ["__version__"]
