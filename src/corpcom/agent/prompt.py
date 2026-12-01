import json
from pathlib import Path
import yaml

from corpcom.mcp_ptc.catalog import ResearchCatalog
from jinja2 import Environment, PackageLoader

def build_workspace_prompt(
    context: dict,
    *,
    initialize_research: bool,
    catalog: ResearchCatalog | None = None,
) -> str:
  """Build a workspace prompt."""
  config_path = Path(__file__).parent / "template" / "prompts.yaml"
  config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
  env = Environment(loader=PackageLoader("corpcom.agent", "template"))
  return env.get_template("system.md.j2").render(
      initialize_research=initialize_research,
      research_domains_json=json.dumps((catalog or ResearchCatalog({}, {})).domains(), ensure_ascii=False),
      workspace_context_json=json.dumps(context, ensure_ascii=False),
      agent_role=config["agent_role"],
  )
