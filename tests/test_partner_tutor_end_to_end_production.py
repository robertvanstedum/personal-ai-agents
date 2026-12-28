"""The same processes, keys and start-up code as test_partner_tutor_end_to_end.py, with every host set to production."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

HERE = Path(__file__).with_name('test_partner_tutor_end_to_end.py')


def test_save_find_and_open_on_production_settings(tmp_path):
    if os.environ.get('MM15_TEST_POSTGRES') != '1':
        pytest.skip('needs the disposable database of the other test')
    done = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', f'--basetemp={tmp_path / "run"}',
                           str(HERE), '-k', 'test_save_find_and_open or held_by_a_spoken_turn or takes_back_one_save '
                           'or takes_it_back'], cwd=HERE.parents[1], capture_output=True,
                          text=True, timeout=180, env={**os.environ, 'PARTNER_TUTOR_TEST_ENV': 'prod'})
    assert done.returncode == 0 and '14 passed' in done.stdout, done.stdout[-3000:]
