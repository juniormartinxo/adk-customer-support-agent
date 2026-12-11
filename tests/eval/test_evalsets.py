"""ADK Eval pelo pytest: trajetória de tools e resposta final, com o modelo real.

Cada pasta tem um eval set (*.test.json) e os critérios (test_config.json):
- tool_trajectory_avg_score: as tools chamadas, comparadas com as esperadas;
- rubric_based_final_response_quality_v1: um modelo juiz confere cada rubrica.

Exige GOOGLE_API_KEY; sem ela, tests/conftest.py pula estes testes.
"""

from pathlib import Path

import pytest
from google.adk.evaluation.agent_evaluator import AgentEvaluator

from support_agent.agent import root_agent

pytestmark = pytest.mark.requires_api_key

EVAL_DIR = Path(__file__).parent


@pytest.mark.parametrize("eval_set", ["orders", "policies"])
async def test_eval_set(eval_set, api_mock):
    await AgentEvaluator.evaluate(
        agent_module=root_agent,
        eval_dataset_file_path_or_dir=str(EVAL_DIR / eval_set / f"{eval_set}.test.json"),
        # Uma rodada por caso, para caber na cota gratuita. O padrão do ADK é 2.
        num_runs=1,
    )
