import pytest
import web.imecaret as mod

CASES = [
    ("imc_caret_measure", (1,)),
    ("imc_composition_delta", (1,)),
    ("imc_completion_hold", (1,)),
    ("imc_blur_cancel", (1,)),
    ("imc_dpr_coord", (1,)),
    ("imc_focus_bind", (1,)),
    ("load_imecaret", (1,)),
    ("build_imecaret", (1,)),
    ("render_imecaret", (1,)),
    ("validate_imecaret", (1,)),
    ("metrics_imecaret", (1,)),
    ("audit_imecaret", (1,)),
    ("fallback_imecaret", (1,)),
    ("determinism_imecaret", (1,)),
    ("replay_imecaret", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
