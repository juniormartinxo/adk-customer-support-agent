"""ADK Eval pelo pytest: trajetória de tools e resposta final, com o modelo real.

Cada pasta tem um eval set (*.test.json) e os critérios (test_config.json):
- tool_trajectory_avg_score: as tools chamadas, comparadas com as esperadas;
- rubric_based_final_response_quality_v1: um modelo juiz confere cada rubrica.

Exige GOOGLE_API_KEY; sem ela, tests/conftest.py pula estes testes.
"""

from pathlib import Path

import pytest
from google.adk.evaluation.agent_evaluator import AgentEvaluator

from atendimento.agent import root_agent

pytestmark = pytest.mark.requer_chave_api

PASTA = Path(__file__).parent


@pytest.mark.parametrize("conjunto", ["pedidos", "politicas"])
async def test_eval_set(conjunto, api_mock):
    await AgentEvaluator.evaluate(
        agent_module=root_agent,
        eval_dataset_file_path_or_dir=str(PASTA / conjunto / f"{conjunto}.test.json"),
        # Uma rodada por caso, para caber na cota gratuita. O padrão do ADK é 2.
        num_runs=1,
    )
