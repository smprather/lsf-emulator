import lsfem
from lsfem.errors import LsfError

def test_identity():
    assert lsfem.__version__ == "0.2.0"
    assert lsfem.EMULATOR_NAME == "LSF emulator"

def test_lsf_error_carries_message_and_exit_code():
    err = LsfError("Queue <foo> does not exist. Job not submitted.")
    assert err.message == "Queue <foo> does not exist. Job not submitted."
    assert err.exit_code == 255
