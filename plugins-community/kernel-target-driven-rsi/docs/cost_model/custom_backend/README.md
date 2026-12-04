# Как подключить свою cost model к CRC

CRC выбирает реализацию по полю `cost_model` в конфигурации оптимизации. Чтобы новое имя заработало, добавьте адаптер в плагин и зарегистрируйте его фабрику. Ниже показана модель `primitive_only`: она использует симулятор CRC с ценами операций из профиля и отключает поправки pointwise, matmul и residual. На её месте можно подключить собственный расчёт. Все пути в шагах ниже указаны от корня `kernel-target-driven-rsi`.

## 1. Реализуйте оценку планов

Создайте `evo_optimization/src/campaign_foundation/primitive_only.py`.

```python
from collections.abc import Iterable

from cost_model import CostModel, Evaluation, OperatorPlan, Profile


class PrimitiveOnlyModel:
    def __init__(self, profile: Profile):
        self.profile = profile
        self.engine = CostModel(
            profile, pointwise_model=None, matmul_model=None, residual_model=None
        )

    def evaluate_plans(
        self,
        plans: Iterable[OperatorPlan],
        *,
        device_id: str | None = None,
        case_scales: dict[str, float] | None = None,
        score_anchors: dict[str, tuple[float, float]] | None = None,
    ) -> Evaluation:
        return self.engine.evaluate_plans(
            plans, device_id=device_id, case_scales=case_scales, score_anchors=score_anchors
        )
```

Для собственного движка замените вызов `self.engine.evaluate_plans` расчётом прогнозов и сборкой `Evaluation`. CRC использует результат следующим образом.

- Сначала CRC передаёт один опорный план. Для каждого его кейса нужен положительный конечный `time_ns`. При сравнении нескольких планов верните по одному `PlanVariant` на входной план, сохраните имена планов и одинаковый порядок кейсов во всех вариантах.
- Все времена задаются в наносекундах. При заданных `case_scales` умножьте прогноз каждого кейса на его коэффициент один раз, сохраните исходное время в `raw_time_ns` и коэффициент в `reference_time_scale`. По этим данным CRC сопоставляет прогнозы с замерами.
- Без `score_anchors` расположите варианты по возрастанию взвешенного среднего времени `score_ns`. При наличии `score_anchors` вычислите `predicted_official_score` по масштабированным временам и отсортируйте варианты по убыванию балла. Для расчёта есть готовая функция `official_score(times, anchors)`. Каждый элемент `anchors` содержит пару `(baseline_ns, hardware_ns)`. [Формула балла](../../../cost_model/scoring.py)
- Если стоимости операции не хватает, верните для кейса `status="incomplete"`, `time_ns=None` и укажите недостающий примитив в `costs`, чтобы CRC мог запросить замер. Для неподдерживаемого плана используйте `unsupported`, для недопустимого — `rejected`. У варианта с неполной оценкой итоговый балл остаётся `None`. При неуверенном ранжировании верните `Evaluation.status="ranking uncertain"` и причину в `reasons`. Политика `calibrated` требует статуса `ranked`.

Пример выше делегирует эти операции встроенному движку. Точные типы входов и результатов описаны в [PlanCostModel и Evaluation](../../../cost_model/evaluate.py) и [OperatorPlan и PlanVariant](../../../cost_model/plan.py).

## 2. Дайте модели имя

В `evo_optimization/src/campaign_foundation/cost_models.py` добавьте импорт и фабрику, а после существующего объявления `COST_MODELS` зарегистрируйте имя.

```python
from .primitive_only import PrimitiveOnlyModel


def _primitive_only(profile, config):
    return CostModelBackend(build=PrimitiveOnlyModel)


COST_MODELS["primitive_only"] = _primitive_only
```

Фабрика получает профиль с уже рассчитанным лимитом UB и настройки кампании. CRC вызывает `build(profile)` при старте и повторно с обновлённым профилем, если появились дополнительные замеры. Конструктор модели должен использовать профиль, переданный именно в этот вызов.

Если у модели есть файл весов или калибровки, загрузите его в фабрике один раз, передайте загруженные данные в `build` и укажите путь в `calibration_files`, например `{"my_model_weights": weights_path}`, где `weights_path` имеет тип `Path`. CRC сохранит SHA256 файла во входных данных запуска. Пример с несколькими калибровками есть во [встроенной фабрике CRC](../../../evo_optimization/src/campaign_foundation/cost_models.py).

## 3. Проверьте адаптер без Ascend

Сохраните тест в `tests/evo_optimization/test_primitive_only.py`. Он создаёт контроллер с тестовой кампанией, проверяет выбор реализации по имени и запрашивает прогноз с калибровкой по кейсам.

```python
from dataclasses import replace

from campaign_foundation.primitive_only import PrimitiveOnlyModel
from campaign_foundation.staged import StagedOptimization
from test_staged import run_inputs


def test_primitive_only(run_inputs):
    campaign, campaign_file, config, *paths = run_inputs
    run = StagedOptimization(
        campaign, campaign_file, replace(config, cost_model="primitive_only"), *paths
    )
    assert isinstance(run.model, PrimitiveOnlyModel)
    plans = (run.reference,)
    raw = run.model.evaluate_plans(plans).variants[0]
    scales = {case.name: 2.0 for case in raw.cases}
    anchors = {case.name: (100_000.0, 1_000.0) for case in raw.cases}
    ranked = run.model.evaluate_plans(plans, case_scales=scales, score_anchors=anchors)
    variant = ranked.variants[0]
    assert variant.name == run.reference.name
    assert variant.predicted_official_score is not None
    assert [case.time_ns for case in variant.cases] == [2 * case.time_ns for case in raw.cases]
```

Из корня плагина выполните `python -m pytest -q tests/evo_optimization/test_primitive_only.py`. Для примера выше ожидается `1 passed`.

## 4. Выберите модель для запуска

Скопируйте [config/optimization.json](../../../config/optimization.json) в `optimization.local.json` и замените значение поля `cost_model` на `"primitive_only"`. Поле `selection_policy` управляет отбором кандидатов и задаётся независимо. Если запускаете установленную копию плагина, обновите её из изменённого checkout по [инструкции установки](../../../README.md#install-and-run).

На хосте Ascend запустите кампанию с новым каталогом результатов и своими путями к входным файлам.

```bash
python scripts/run_optimization.py --config optimization.local.json \
  --campaign campaign.json --baseline-source /path/to/baseline \
  --reference reference.json --profile /path/to/fingerprint/profile.json \
  --root /path/to/new-run
```

В файле `optimization/cycle-*/<stage>/ranking.json` поле `contracts.source.cost_model` покажет `primitive_only`. Чтобы снова использовать встроенную модель, укажите `"cost_model": "crc"` в конфиге следующего запуска.
