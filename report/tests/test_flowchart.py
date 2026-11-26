import json
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


REPORT_ROOT = Path(__file__).resolve().parents[1]
BUILD_SCRIPT = REPORT_ROOT / "scripts/flowchart/build_graphml.py"
RENDER_SCRIPT = REPORT_ROOT / "scripts/flowchart/render_preview.py"


class FlowchartIntegrationTests(unittest.TestCase):
    def test_semantic_json_generates_graphml_and_svg(self):
        document = {
            "diagram": {
                "nodes": [
                    {"id": "start", "type": "terminator", "label": "Начало"},
                    {
                        "id": "step",
                        "type": "process",
                        "label": "Выполнить шаг",
                        "comment": "Пояснение к шагу",
                    },
                    {"id": "end", "type": "terminator", "label": "Конец"},
                ],
                "edges": [
                    {"id": "e1", "source": "start", "target": "step"},
                    {"id": "e2", "source": "step", "target": "end"},
                ],
            }
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "example.json"
            graphml = root / "example.graphml"
            svg = root / "example.svg"
            source.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

            built = subprocess.run(
                ["python3", str(BUILD_SCRIPT), "--rebuild-layout", str(source), str(graphml)],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            rendered = subprocess.run(
                ["python3", str(RENDER_SCRIPT), str(source), str(svg), "--layout", "grid", "--strict"],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(rendered.returncode, 0, rendered.stdout + rendered.stderr)
            ET.parse(graphml)
            ET.parse(svg)
            graphml_text = graphml.read_text(encoding="utf-8")
            self.assertIn(
                'name="com.yworks.flowchart.style.orientation" value="2"',
                graphml_text,
            )
            saved = json.loads(source.read_text(encoding="utf-8"))
            self.assertIn("layout", saved["diagram"])
            self.assertEqual(saved["diagram"]["layout"]["positions"]["start"]["row"], 0)

    def test_makefile_and_agent_contract_include_flowcharts(self):
        makefile = (REPORT_ROOT / "makefile").read_text(encoding="utf-8")
        agents = (REPORT_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("generate-flowcharts", makefile)
        self.assertIn("src/images/flowcharts", agents)
        self.assertIn("generate-yed-flowchart/SKILL.md", agents)


if __name__ == "__main__":
    unittest.main()
