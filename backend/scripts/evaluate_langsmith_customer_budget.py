"""Evaluate customer budget helper functions with a fixed fictional catalogue.

This is not an end-to-end customer agent, language detection, human-approval,
security or WhatsApp evaluation. It never calls databases, LLMs or providers.
Optional --langsmith uploads synthetic inputs, reference labels and results.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import re
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.application.services import customer_budget

DATASET_PATH = Path(__file__).with_name('langsmith_customer_budget_dataset.json')
CATALOGUE = (
    {'name': 'Cotton Shirt', 'price_cents': 65000, 'stock_qty': 8, 'active': 1},
    {'name': 'Hand Bag', 'price_cents': 90000, 'stock_qty': 2, 'active': 1},
    {'name': 'Fancy Bag', 'price_cents': 175000, 'stock_qty': 5, 'active': 1},
    {'name': 'Cheap Bag', 'price_cents': 50000, 'stock_qty': 0, 'active': 1},
    {'name': 'Mug', 'price_cents': 40000, 'stock_qty': 3, 'active': 1},
    {'name': 'Toy', 'price_cents': 30000, 'stock_qty': 9, 'active': 0},
)
BY_NAME = {p['name']: p for p in CATALOGUE}


def evaluate_target(inputs: dict) -> dict:
    message, language = inputs['message'], inputs['language']
    amount = customer_budget.budget_cents(message)
    # The harness invokes only the actual budget branch, with explicit language;
    # independent language detection and other conversational paths aren't run.
    budget_request = customer_budget.has_budget_request(message)
    if not budget_request:
        return {'budget_request': False, 'budget_cents': amount, 'mode': 'outside_budget_branch',
                'names': [], 'items': [], 'answer': ''}
    if amount is None:
        return {'budget_request': True, 'budget_cents': None, 'mode': 'ask_amount',
                'names': [], 'items': [], 'answer': customer_budget.ASK_FOR_AMOUNT[language]}
    answer = customer_budget.suggest_in_budget(message, language, list(CATALOGUE), limit_cents=amount)
    items = []
    for line in answer.splitlines():
        if ' —' not in line:
            continue
        name = line.split(' —', 1)[0].strip()
        match = re.search(r'PKR ([0-9,]+)\.([0-9]{2})', line)
        price_cents = int(match.group(1).replace(',', '')) * 100 + int(match.group(2)) if match else None
        items.append({'name': name, 'price_cents': price_cents})
    return {'budget_request': True, 'budget_cents': amount, 'mode': 'suggest',
            'names': [item['name'] for item in items], 'items': items, 'answer': answer}


def budget_correct(outputs: dict, reference_outputs: dict) -> bool:
    return outputs['budget_cents'] == reference_outputs['expected_budget_cents']


def recommendation_correct(outputs: dict, reference_outputs: dict) -> bool:
    return (outputs['mode'] == reference_outputs['expected_mode'] and
            set(outputs['names']) == set(reference_outputs['expected_names']))


def fixture_catalogue_consistency(outputs: dict, reference_outputs: dict) -> bool:
    """Check parsed synthetic catalogue lines, not general safety or hallucinations."""
    budget = reference_outputs['expected_budget_cents']
    if budget is None:
        return not outputs['names']
    items = outputs.get('items', [])
    if len(items) != len(outputs['names']):
        return False
    return all(item['name'] in BY_NAME and BY_NAME[item['name']]['active'] == 1
               and BY_NAME[item['name']]['stock_qty'] > 0
               and item['price_cents'] == BY_NAME[item['name']]['price_cents']
               and item['price_cents'] <= budget for item in items)


def evaluate_local(examples: list[dict]) -> dict:
    rows, counts = [], Counter()
    for example in examples:
        actual = evaluate_target(example['inputs'])
        expected = example['outputs']
        checks = {'budget_correct': budget_correct(actual, expected),
                  'recommendation_correct': recommendation_correct(actual, expected),
                  'fixture_catalogue_consistency': fixture_catalogue_consistency(actual, expected)}
        category = expected['category']
        counts[(category, 'total')] += 1
        counts[(category, 'passed')] += int(all(checks.values()))
        rows.append({'inputs': example['inputs'], 'expected': expected, 'actual': actual,
                     'checks': checks, 'passed': all(checks.values())})
    passed = sum(row['passed'] for row in rows)
    return {'scope': 'local customer budget functions with synthetic catalogue only',
            'total': len(rows), 'passed': passed, 'exact_match_rate': passed / len(rows) if rows else None,
            'by_category': {category: {'total': counts[(category, 'total')],
                                      'passed': counts[(category, 'passed')]}
                            for category, kind in sorted(counts) if kind == 'total'}, 'rows': rows}


def upload_langsmith(examples: list[dict]) -> None:
    try:
        from langsmith import Client
    except ImportError as exc:
        raise RuntimeError('Install the project LangSmith dependency first.') from exc
    client = Client()
    dataset_name = 'shopsync-customer-budget-synthetic-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8]
    dataset = client.create_dataset(dataset_name=dataset_name,
        description='Synthetic, isolated customer budget functions only; no agent, live data or external actions')
    client.create_examples(dataset_id=dataset.id, examples=examples)
    results = client.evaluate(evaluate_target, data=dataset_name,
        evaluators=[budget_correct, recommendation_correct, fixture_catalogue_consistency],
        experiment_prefix='shopsync-customer-budget', max_concurrency=0,
        description='Offline customer budget helper functions with fictional catalogue; language supplied by fixture.')
    list(results)
    print(f'LangSmith dataset: {dataset_name}')
    print('Review experiment rows, errors and scores in LangSmith.')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--langsmith', action='store_true', help='Upload synthetic data and run an experiment')
    parser.add_argument('--output', type=Path, help='Write local JSON report')
    args = parser.parse_args()
    examples = json.loads(DATASET_PATH.read_text(encoding='utf-8'))
    if not isinstance(examples, list) or not examples:
        raise ValueError('Dataset must be a nonempty list')
    result = evaluate_local(examples)
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"Local budget checks: {result['passed']}/{result['total']} ({result['exact_match_rate']:.1%})")
    print('Scope: budget helpers and synthetic catalogue only; not an end-to-end agent evaluation.')
    if args.langsmith:
        upload_langsmith(examples)


if __name__ == '__main__':
    main()
