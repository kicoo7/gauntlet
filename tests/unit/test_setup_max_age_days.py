import pytest

from gauntlet import config
from gauntlet.errors import UsageError
from tests.conftest import Repo


def test_the_setup_age_limit_is_three_days_by_default(repo: Repo) -> None:
    assert config.load(repo.root).setup_max_age_days == 3


def test_the_file_sets_the_setup_age_limit(repo: Repo) -> None:
    repo.write(".gauntlet.json", '{"setupMaxAgeDays": 10}')

    found = config.load(repo.root)

    assert found.setup_max_age_days == 10
    assert found.extra == {}


@pytest.mark.parametrize("value", ["0", "-1", "2.5", '"3"', "true"])
def test_a_setup_age_limit_that_is_no_whole_number_of_one_or_more_is_refused(
    repo: Repo, value: str
) -> None:
    repo.write(".gauntlet.json", f'{{"setupMaxAgeDays": {value}}}')

    with pytest.raises(UsageError, match="'setupMaxAgeDays' must be a whole number of 1 or more"):
        config.load(repo.root)
