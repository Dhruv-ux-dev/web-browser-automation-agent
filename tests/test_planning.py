import pytest

from browser_agent.planning import Plan, executor_prompt, parse_plan, wants_table


def test_parses_json_plan():
    plan = parse_plan('{"steps": ["Open books.toscrape.com", "Save the rows"], "output": "table"}')
    assert plan == Plan(["Open books.toscrape.com", "Save the rows"], "table")


def test_parses_json_in_a_code_fence_with_text_around_it():
    reply = 'Here is the plan:\n```json\n{"steps": ["Open {the} page", "Read it"], "output": "TEXT"}\n```\nDone.'
    assert parse_plan(reply) == Plan(["Open {the} page", "Read it"], "text")


def test_falls_back_to_a_numbered_list():
    assert parse_plan("1. Open example.com\n2) Read the heading\n- Answer") == Plan(
        ["Open example.com", "Read the heading", "Answer"]
    )


@pytest.mark.parametrize("reply", ["", "   ", "I cannot plan this.", '{"steps": []}', '{"steps": "x"}'])
def test_returns_none_without_steps(reply):
    assert parse_plan(reply) is None


def test_caps_the_number_of_steps():
    reply = '{"steps": [' + ", ".join(f'"step {i}"' for i in range(10)) + "]}"
    assert len(parse_plan(reply).steps) == 6


@pytest.mark.parametrize(
    ("task", "expected"),
    [
        ("Give me a table of the first 10 books", True),
        ("Export the results as CSV", True),
        ("List the top 5 story titles", True),
        ("Open example.com and tell me the heading", False),
    ],
)
def test_wants_table(task, expected):
    assert wants_table(task) is expected


def test_executor_prompt_includes_plan_table_and_retry_note():
    prompt = executor_prompt("Find prices", Plan(["Open the shop", "Read prices"]), table=True,
                             previous_error="model API error 500")
    assert prompt.startswith("Task: Find prices")
    assert "1. Open the shop\n2. Read prices" in prompt
    assert "webdata_save_table" in prompt
    assert "A previous attempt failed: model API error 500" in prompt
    assert executor_prompt("Hi", None, table=False) == "Task: Hi"
