# Текущее состояние ReflexMesh

Последняя статическая сверка: 2026-11-08, кодовая база `c7e5c02` (PR #18). Разделы о текущем коде V0.6
(«Пока отсутствует», «Текущая работа», «Общий браузерный путь», покрытие INV-16) сведены с датированной строкой V0.6
в таблице ниже и с отчётами, на которые она ссылается; это чтение документов и исходников, новых прогонов при сверке нет.
Предыдущая статическая сверка: 2026-10-12, кодовая база PR #10
[4a8385f](https://github.com/AndrewMoryakov/ReflexMesh/commit/4a8385f08b15ecdbdf96ad262f95c3673f94637e).
Общий браузерный путь, fixture Task API/MCP и Pi-пакет присутствуют в этой
проверяемой ветке. Это не утверждение о слиянии PR или закрытой приёмке.
Сверка и сопутствующие исправления review проверены только чтением исходников;
новых тестовых, браузерных или модельных прогонов не выполнялось.
Ещё раньше: 2026-10-11, кодовая база
[b17813b](https://github.com/AndrewMoryakov/ReflexMesh/commit/b17813b25f8b6086c35d8220c461df43518bed53).
Новых тестовых, браузерных или модельных прогонов при этой сверке не выполнялось.
Прогоны общего браузерного пути V0.6 (M1–M2) от 2026-10-11 сделаны на локальной интеграционной ветке
`integrate/v0.6-into-main` (коммит `e5187be`; на дату отчёта ветка не была отправлена
и не была слита в `main`; CLI-свидетельство записано на `fc765d6`); подробности и оговорки —
[отчёт M1–M2](research/V0.6-M1-M2-2026-10-11.md). Остальные утверждения этого файла относятся к своей дате и кодовой базе.
Историческая проверка routing от 2026-09-24 использовала ранний контрактный baseline
[62ccf0d](https://github.com/AndrewMoryakov/ReflexMesh/commit/62ccf0d29c5d0e599f92561b4d8da3f980d63719).
Последующий live-прогон и расширенные сценарии имеют собственные commit и среду в отчётах.
Live gate V0.2 закрыт 2026-09-24 для `openrouter:~typesafe/jev-latest` на коммите 7c03412 ([отчёт](research/V0.2-live-openrouter.md)).

Концепция уточнена: ReflexMesh — универсальное ядро решений и координации,
браузер — первый execution-сценарий V1.0, desktop — последующее расширение.
Текущий приоритет разработки — функциональная приёмка M5 [V0.6 Browser Core](specs/V0.6-browser-core.md)
(проверки F01–F12 раздела 16): M1–M4 реализованы, сравнение режимов M5 проведено 2026-11-06, F-проверки выполнены 2026-11-10 (ниже). Краткий ориентир —
[CURRENT_DIRECTION](CURRENT_DIRECTION.md); открытая приёмка fixture V0.5
сохраняется и не подменяет этот приоритет.
Прямые API/MCP tools, CLI/скрипты
и другие исполнители обозначены как целевые направления. Эти классы исполнителей не реализованы
и не включены дополнительно в V1.0. Текущий CUA/LLM/PERCEPTION — ограниченный
экспериментальный каталог, а не окончательная классификация проекта.

## Реализация и имеющиеся свидетельства

| Область | Реализация | Свидетельства / ограничения |
|---|---|---|
| V0.1 | Task 0.1, stub RoutingDecision 0.1, CLI, валидация | [Отчёт V0.1](research/V0.1-validation.md): 10 тестов, включая 64 сочетания маршрутов |
| V0.2 | HTTP-клиент JevRouter; решение 0.2; фильтрация, отказы и trace | [Отчёт V0.2](research/V0.2-validation.md): всего 21 тест; настоящий upstream server в demo |
| V0.2 live | ReflexMesh → JevRouter → OpenRouter → `typesafe/jev-1.13-20260917` | [Live-отчёт](research/V0.2-live-openrouter.md): 5/5 пунктов pass, вызовы подтверждены ledger OpenRouter; typesafe напрямую не проверен. [Расширенные сценарии](research/V0.2-live-extended-openrouter.md): все три маршрута, RU/EN, пары, 5 повторов, live-ошибка провайдера |
| Upstream | JevRouter на закреплённом commit f944acb | Проверено HTTP/contract и live через OpenRouter |
| V0.4 | SystemOneHarness + Browser Use под контролем runtime на фикстуре | [Исторический spike](research/V0.4-spike.md): 18/18 детерминированных и 12/12 Jev-прогонов; ограниченный стенд и среда |
| V0.5, экспериментально | `reflexmesh run`, supervisor/worker, отмена/dispatch, лимиты, TextSlots, SOH-адаптер и fixture verifier реализованы в репозитории | Исторически записано U 36/36; исходный SHA `1887114` недоступен. [Отдельное ревью](research/V0.5-review-2026-09-25.md) сообщает воспроизведение U на `fe088e6` и один Chromium smoke, не зачтённый в B. [Оговорки о происхождении и покрытии](research/V0.5-U-acceptance.md#static-review-addendum-2026-10-07); B/J acceptance открыт |
| Поздние fixture изменения, статически | Обязательный completion gate, закрытые свидетельства передачи TextSlots, атомарный claim фикстуры, привязка сессии и terminal fencing есть в текущем коде | [Completion/slots](guides/V0.5-local-run.md#completion-assessment-gate), [fixture ownership](guides/V0.5-local-run.md#controlled-fixture-claims-and-attempt-bound-results); это не новые выполненные регрессии и не полная приёмка |
| V0.6 Browser Core | В проверяемой ветке есть `browser-task/0.1`, общий DOM-адаптер, провайдеры решений, контролируемый прогон, `reflexmesh browser run` и read-only `reflexmesh browser view` ([руководство](guides/V0.6-browser-run.md)) | [Отчёт M1–M2](research/V0.6-M1-M2-2026-10-11.md): M1 — сценарий на реальном Chromium (script-провайдер, сайт без разметки ReflexMesh) и отказ от устаревшего узла проверены; M2 — механика (допуск, TextSlots, бюджеты, трасса) проверена на script и на заглушке эндпоинта; **настоящий Jev не запускался** (нет ключа); `completed` недостижим без verifier (M4); handoff-продолжения (M3) нет; 63 новых теста, модуль с браузером 21/21 в трёх прогонах подряд; отдельно (2026-10-12) read-only страница хода прогона `reflexmesh browser view` с 14 тестами. Эти сведения сохраняют свои даты и исходную кодовую базу, а не подтверждают текущий head. **2026-10-13:** [первые прогоны с настоящим Jev](research/V0.6-jev-run-2026-10-13.md) (`typesafe/jev-1.13-20260917` через OpenRouter) на демо-задаче: Jev сам выбрал операции, цели и слоты, путь пройден; в первом прогоне заметка сохранена 9 раз — проверка повтора изменяющего действия была привязана к состоянию страницы, исправлено (`repeated_mutation`), во втором прогоне одна заметка и `needs_handoff/no_progress`; `completed` по-прежнему недостижим (M4). Тогда же подключена [локальная laya-browser](research/V0.6-laya-local-provider-2026-10-13.md) через переходник — дополнительный провайдер, для нужд ReflexMesh недостаточен. **2026-10-13, M4a:** [общий проверяющий страницы](research/V0.6-M4a-verifier-2026-10-13.md) — `page_match`, `scoped_extract`, `revisit_match` проверяются runtime на каждом наблюдении, со структурной привязкой и повторным открытием документа через шлюз; на демо-задаче (ревизия 2) критерий `pass` и со script, и с Jev, но итог `incomplete/verification_unknown`: `ownership`, `no_uncertain_repeats` и эффекты кликов не установлены. **2026-10-13, M4b–M4c:** [первый `completed`](research/V0.6-M4bc-completed-2026-10-13.md) — реестр зарегистрированных проверок (`--checks`, вид `order_desk` — оракул только демо-сайта) закрывает эффекты и повторы, владение браузерной сессией подтверждается в области «сессия, запущенная попыткой»; на демо-задаче `order-note-verified` `completed/verified` и со script, и с Jev. На сайте без зарегистрированного источника `completed` недостижим. **2026-10-13, M3:** [handoff в той же сессии](research/V0.6-M3-handoff-2026-10-13.md) — `BrowserCore` (embedding): сессия удерживается под lease с одноразовым токеном, новая попытка с новым owner epoch и общим бюджетом, режимы `jev` (новая ревизия) и `llm` (до пяти шагов из конечных вариантов); недостающее значение с настоящим Jev разрешено новой ревизией в том же браузере до `completed`, неоднозначность — только детерминированно. **2026-10-13:** [сервис сессий](research/V0.6-session-service-2026-10-13.md) `reflexmesh browser serve` (Unix-сокет 0600, `submit`/`resume`/`cancel`/`status`/`shutdown`) — продолжение из CLI; цепочка с настоящим Jev и одним шагом помощи дошла через него до `completed`; одноразовый `browser run` продолжения по-прежнему не предлагает. **2026-10-13:** [браузерный путь на нативном Windows](research/V0.6-windows-2026-10-13.md) (`browser run`, `serve` через именованный канал с ключом, `view`); проверен на Windows 11 сценарием и тестами, настоящий Jev с Windows не запускался (openrouter.ai оттуда отвечает 403 без VPN). **2026-11-05:** [прогоны на Windows](research/V0.6-windows-2026-11-05.md): настоящий Jev за рабочим столом владельца дошёл до `completed` в одном прогоне; цепочка дошла до `completed` с помощью сценария в роли LLM, Jev сам заказ в ней не открывал. [Эксперимент с целями](research/V0.6-goal-wording-2026-11-05.md): исход зависит от текста цели, ни одна из трёх проверенных не провела Jev через цепочку. [Возврат на `start_url` при новой ревизии](research/V0.6-goal-restart-2026-11-05.md) как внешний эксперимент: Jev сам прошёл цепочку в 7 из 15 (одна из целей 5 из 5). [`restart: true`](research/V0.6-restart-2026-11-05.md) при продолжении есть в коде: цепочка демо 3 из 3 самим Jev; на многошаговой форме он безопасен, но бесполезен. [Поле `fields` у слотов](research/V0.6-slot-fields-2026-11-05.md): без него Jev подставлял чужое значение и один раз записал его на сервер; с ним на многошаговой форме 10 из 10 и ни одной неверной записи. Защита действует, только если вызывающий агент заполнил `fields`. [M5](research/V0.6-M5-protocol-2026-11-05.md): протокол сравнения и режим L готовы и проверены на демо-сайте. **2026-11-06:** [сравнение на 30 заданиях на 10 реальных сайтах](research/V0.6-M5-results-2026-11-06.md), 270 запусков: по внешнему оракулу J0 40, J1 73, L 65 из 90; `completed` ни разу (на чужих сайтах недостижим); ложных заявлений `finish` 2, 3 и 1. После ревью (2026-11-07) в приборе найдены и исправлены три дефекта: стоимость L и J1 и успех J1 в этом прогоне — нижние границы. Два задания блокирует проверка повтора самого ReflexMesh (повторная запись и прокрутка без смены подписи страницы); лимит времени не действует при повисшей навигации; третий повтор прогнан заново из-за сбоя сети. [Исправлено после сравнения](research/V0.6-scroll-and-deadline-2026-11-06.md): прокрутка из нового положения окна больше не повтор, сторож при зависшем драйвере сам завершает процессы браузера (тест: 42.8 с против предела 20 с при лимите 5 с); поиск процессов профиля на Windows идёт через WMI (2.1 с против 0.4 с на поиск, завершение попытки 8.5 с против 1.4 с), без отбора по имени; сайты M5 новым кодом не запускались. **2026-11-07:** [F06 и F11](research/V0.6-F06-F11-2026-11-07.md): F11 покрыта, пробы нашли и закрыли утечку значения слота в рамку чужого источника; F06 покрыта для того, что называет gate (повтора через Jev, LLM и resume нет), но при оборванном ответе на сервер приходит 2-3 POST на одно нажатие: метка в теле формы показывает, что форма отправлена один раз, а повторно дошёл тот же запрос; что его переслало, не установлено, ReflexMesh это только обнаруживает. Остальные F-проверки, кроме F07, не закрыты, поэтому режим по умолчанию не выбран. Готовность на произвольных сайтах не подтверждена |
| Fixture Task API / MCP / Pi, экспериментально | `src/reflexmesh/api` содержит TaskService и stdio MCP с `reflexmesh_submit`, `reflexmesh_status`, `reflexmesh_cancel`, `reflexmesh_continue`; `integrations/pi` содержит extension и skill ([руководство](guides/V0.6-mcp-pi.md), [контракт Task API](specs/V0.6.md)) | Принимается `execution-task/0.1`; продолжение создаёт связанную попытку со свежим браузером и остатком бюджета. Это не общий `browser-task/0.1` API и не M3 в той же сессии. Наличие кода и acceptance runners не закрывает приёмку MCP/Pi или V1.0; свежих результатов для текущего head нет |
| Платформы V0.1/V0.2 routing | Linux/Python 3.12.14/Node 24.19.0; Windows 11/Python 3.13.15/Node 24.15.0 | В историческом прогоне 25 тестов прошли на обеих платформах (Windows-специфичный timeout в тесте исправлен в 599b58d) |

Числа тестов и конфигурации относятся к указанным в отчётах прогонам;
актуализация документации сама по себе не является новым runtime-прогоном.
Stub остаётся провайдером по умолчанию. `--provider jevrouter` — явное включение
HTTP-пути; выбранный маршрут никогда не означает выполненную пользовательскую задачу.

## Пока отсутствует

- Остальное общее браузерное ядро V0.6 (M1–M4 реализованы, сравнение M5 проведено, F-проверки F01–F12 выполнены: 2026-11-10 на `main` (`73f4150`): журнал F-проверок прошёл три раза из чистого процесса в Edge 144 на Windows, 66 тестов из 66 в каждом проходе, все пункты F01–F12 `pass`, кроме «route and fixture API compatible» (`gap` в журнале: это весь набор тестов на Linux, 829 тестов, 2 ошибки только из-за отсутствия `psutil` в Python хоста, с `psutil` те же тесты проходят); неудачных входов 0. Не проверено: Chrome и другие браузеры на этом коммите, повторное ревью Codex для #21–#24 (слиты без него: лимит Codex). Режим по умолчанию не выбран: это решение раздела 17); зарегистрированные проверки
  эффектов для реальных сайтов, без них `completed` там недостижим; предотвращение (а не обнаружение) ухода на чужой
  origin и повторной доставки того же запроса после оборванного ответа; press_key/focus_region; содержимое рамок
  другого источника.
- Handoff в той же живой сессии на fixture-пути: fixture HarnessStrategy закрывает environment после своего
  segment. У общего пути продолжение в той же сессии есть с M3 (2026-10-13).
- Live-подтверждение прямого провайдера typesafe.
- Завершённая приёмка V0.5. Экспериментальный runtime уже есть в коде, но B/J-матрицы
  с необходимыми повторами не закрыты. Исторический U-результат не подтверждает
  полное покрытие: C12 проверяет очистку логов только при `executor_unavailable`,
  до браузерных действий, и пропускается при установленном Browser Use.
  См. [дополнение к U-отчёту](research/V0.5-U-acceptance.md#static-review-addendum-2026-10-07).
- Cua and desktop actions; recovery and a durable execution receipts store.
- MCP-интерфейс общего Browser Core (`browser_task`, `browser_resume`, `browser_cancel`)
  и его Pi-путь; существующий fixture MCP/Pi их не реализует. HTTP Task API.
- OCR/VLM, ClawBridge, Skyvern, Ui.Vision, Jev meso-supervisor.

Оставшиеся пустые модули/каталоги являются каркасом; это не относится к
`src/reflexmesh/api`, `runtime/handoff.py` и Pi-пакету. Наличие stdout trace
в V0.2 не равно полноценному audit trail задач; upstream хранит собственные receipts.

## Экспериментальный режим переданной сессии (2026-12-29)

Дополнение M3 на базе `623c0e3`: CLI browser run/serve и BrowserCore принимают
операторскую конфигурацию локального CDP и полного page target ID; в первой
попытке не навигируют на start_url, не закрывают/удаляют внешний браузер,
используют per-user lease, перепроверку target/origin, отдельный сохраняемый
каталог загрузок и отказ от неявной передачи приватных наблюдений модели.
Переключение вкладок и restart не поддержаны. BrowserUse storage state не
сохраняется; внешний ownership unknown, completed недостижим.
[Инструкция](guides/V0.6-browser-run.md#attach-to-an-existing-browser).
Локально: `PYTHONPATH=src:tests python -m unittest test_v06_browser_attachment
 test_v06_browser_control test_v06_browser_contract test_v06_browser_portability
 test_v06_browser_real -q` — 113 проверок, 67 успешных, 46 пропущено
(закреплённые браузерные зависимости/доступ к реальному браузеру отсутствуют).
Детерминированные проверки не являются live-прогоном: полноценное подключение
к реальному Chromium с pinned stack, скачивание и авторизованные сайты ещё
не доказаны. Исторические F-проверки относятся только к своим условиям.

**Продолжение RM-A1, 2026-12-29 (кандидат поверх PR #31, `957e34f`).**
Обнаружена регрессия главного CLI: переменная исходного ArgumentParser
перезаписывалась при добавлении attachment flags. Исправлена, используются
реальные вызовы CLI в тестах. CLI script для attach не угадывает первый
вариант при отсутствии параметра выбранного действия. Добавлены локальная
команда `browser inspect-download` (стабильный файл, размер, SHA-256,
PDF envelope; семантика файла и эффекты unknown) и реальный opt-in тест
экспорта синтетической PDF-выписки из предварительно открытой тестовой сессии.
Приёмка attachment по-прежнему открыта. Закреплённые Browser Use 0.13.10
и SOH 0.4.0 установлены из git commits; в текущем Linux-окружении Chromium
отсутствует (Playwright CDN 403), открытие локальных TCP/Unix сокетов запрещено.
Проверки на кандидате: целевой набор (V0.1, attachment/download/control/
contract/portability/verifier/checks/real) — 161 тест, 101 PASS, 60 SKIP;
широкий набор V0.6 browser до финальных правок — 261, 20 ошибок
от запрета локальных сокетов, 102 SKIP. PDF синтетической фикстуры
успешно прочитан pypdf вне браузера. Не считать пропущенные/невыполнимые
live проверки пройденными. Команда для локального стенда: руководство выше.

## Текущая работа и прежние открытые gates

Следующая разработка — функциональная приёмка M5 по [ROADMAP](ROADMAP.md): решение о режиме по умолчанию по разделу 17 (F-проверки F01–F12
раздела 16 выполнены 2026-11-10, см. выше и [отчёт](../experiments/v06/f_checks/REPORT-2026-11-08.md)); существование
fixture MCP/Pi этот порядок не меняет. При переиспользовании
runtime проверяются и исправляются необходимые control/evidence gaps.
Полная fixture приёмка V0.5 остаётся открытой; ни её старый U-результат,
ни новый план не дают права объявлять browser core готовым. Подробные
условия M1–M5 и новой приёмки задаёт V0.6.

Ниже — состояние ранее исследованных путей, а не очередь следующих задач.

Live gate V0.2 закрыт для OpenRouter ([отчёт](research/V0.2-live-openrouter.md));
typesafe требует отдельного прогона. Подробности — [V0.2](specs/V0.2.md).
V0.3 выполнен по [утверждённому протоколу](specs/V0.3.md): вердикт **useful**
([отчёт](research/V0.3-routing.md)). Jev: accuracy 1.00 (как gpt-5.5), rules 0.65
(на непредусмотренных формулировках 0.13), p50 0.6 с против 6.4 с, ≈ $0.00002 против ≈ $0.002
за решение. Слабое место — смысловой отказ: Jev выбирает ближайший разрешённый маршрут
(корректный отказ 25% против 79% у LLM). [V0.3b](research/V0.3b-refusal.md): кандидат `NONE`
поднимает корректный отказ Jev до 96% без потерь на обычных задачах; реализовано в адаптере
([ADR-0003](architecture/ADR-0003-none-candidate-refusal.md), [live-проверка](research/ADR-0003-live-check.md)). V0.5 остаётся открытым прежним acceptance gate.
Правила INV-03 уточнены через [ADR-0002](architecture/ADR-0002-routing-effects-and-loop-control.md).
Эта статическая актуализация не добавляет новых execution-свидетельств.
Исторические V0.4-прогоны и V0.5 smoke описаны отдельно; smoke не закрывает B/J.

## Известные границы реализации

- capabilities/allowed_routes — объявления и routing-фильтр, не проверка доступности исполнителей или полноценная авторизация.
- Адаптер routing делает исходящий HTTP к loopback JevRouter без proxy/redirect/retry.
  Есть локальный stdio MCP Task API над fixture `run`; HTTP Task API отсутствует.
  Экспериментальный `run` дополнительно использует браузер, HTTP-фикстуру и выбранный action provider.
- Socket I/O timeout адаптера routing не является общим wall-clock deadline. У `run` есть отдельный deadline супервизора; полное соответствие V0.5/INV-10 остаётся открытым.
- Runtime V0.5 использует POSIX `fork` и требует Linux/WSL; исторические Windows-проверки routing не подтверждают поддержку `run` на native Windows.
- Пять постусловий verifier используют состояние/события сервера: `settings_saved`,
  `form_submitted_once`, `export_completed_once`, `account_intact`, `support_request_sent_once`.
  Сопутствующее source-исправление review добавляет связанный с попыткой `/support`:
  один POST и прирост счётчика на один, имя/email из указанных слотов и непустое
  сообщение, равное одному из принятых слотов. Это свидетельство отправки,
  не доказательство конкретного вызова ввода; новое выполнение проверки не заявляется.
  Для `current_page` нужно соответствующее наблюдение браузера с текущим URL и целью;
  исторического GET недостаточно.
- Completion gate требует `pass` всех шести обязательных execution constraints,
  успешных постусловий и определённости эффектов. `runtime.budget` оценивает
  локальные счётчики; `runtime.immutable_slots` — точный payload, переданный
  поддерживаемому драйверу, при полном закрытом наборе свидетельств. Потеря
  свидетельств даёт unknown, доказанная подмена текста — sticky fail. Это
  не доказывает фокус, итоговый DOM или внутреннее поведение Browser Use.
- Атомарный fixture claim, server-bound эффекты, привязка private profile/session
  и terminal fencing имеют ограниченную область. `runtime.ownership` может
  фиксировать доказанную смену identity как sticky fail, но не получает pass:
  исключительный контроль браузера/OS не доказан. Неопределённая очистка оставляет
  фикстуру в quarantine. См. [область гарантии](guides/V0.5-local-run.md#controlled-fixture-claims-and-attempt-bound-results).
- В текущем коде fixture оценки `runtime.permissions`, `runtime.dispatch_ordering`
  и `runtime.no_uncertain_repeats` могут получать pass при полном наборе
  свидетельств gate и сервера. Это статическое свойство реализации, не результат
  нового прогона; исторические unknown не переписываются. Неизвестное ownership
  или любое другое обязательное unknown по-прежнему исключает completed.
  Поздние slot/ownership и review-исправления не проверялись новым прогоном в этой сверке.
- Реальные selector-map/node-identity пробы и smoke описаны в [ревью V0.5](research/V0.5-review-2026-09-25.md). Идентичность документа/фрейма, enabled, назначение формы и ревизия политики остаются неполными; приёмочные B/J-повторы ещё нужны.
- `is_stub=false` и provenance от локального сервиса не доказывают обращение к модели.
- `needs_confirmation` возвращает предложение; механизма подтверждения и последующего исполнения пока нет.
- Отказ, ошибка и выбранный маршрут имеют разные исходы; автоматического fallback на stub нет.

### Общий браузерный путь (код проверяемой ветки)

- Запускается `reflexmesh browser run` на Linux/WSL и с 2026-10-13 на нативном Windows
  ([отчёт](research/V0.6-windows-2026-10-13.md)); цикл идёт в вызывающем процессе с потоком-сторожем, а не в
  изолированном supervisor-процессе. Chromium может потребовать `--no-sandbox` (результат это фиксирует).
- Строки `runtime.permissions`, `dispatch_ordering`, `immutable_slots`, `budget` получают pass по свидетельствам
  шлюза и реестра слотов; `ownership` и `no_uncertain_repeats` остаются `unknown`. Критерии задачи — `unknown`
  (verifier M4 нет), поэтому попытка не бывает `completed`.
  С 2026-10-13 критерии `page_match`/`scoped_extract`/`revisit_match` проверяются (M4a) и могут получить pass/fail;
  попытка по-прежнему не бывает `completed`, пока `ownership`, `no_uncertain_repeats` и эффекты не установлены.
  С 2026-10-13 (M4b–M4c) `ownership` получает pass в области «сессия, запущенная попыткой» (чужой клиент на
  отладочном порту — fail), а `no_uncertain_repeats` и эффекты — только по зарегистрированному источнику (`--checks`);
  `completed` достижим лишь при нём, сейчас — только на демо-сайте.
- Эффект клика и ввода на сервере остаётся `unknown`; интерфейсное наблюдение (`ui_effect`) — не серверный эффект.
- Изменяющее действие, уже отправленное на том же документе (URL), повторно не отправляется (`repeated_mutation`),
  как бы ни изменилась страница; то же действие в неизменном состоянии — `repeated_action`; три цикла без нового
  состояния — `needs_handoff/no_progress` (с 2026-10-13, после прогона Jev с девятью сохранениями).
- Редирект на чужой origin обнаруживается после запроса (`blocked/policy_denied`), не предотвращается.
- Возможности `press_key` и `focus_region` объявлены `false`. С 2026-11-07 (F11) после проб объявлены `frames: true`
  (только содержимое рамок того же источника, что и страница), `open_shadow_dom: true` и `cross_origin_frames: false`;
  содержимое рамки другого источника не предлагается и учитывается в покрытии
  ([заметка](research/V0.6-F06-F11-2026-11-07.md)). Читает ли проверка runtime значения внутри рамки, не проверялось.
- При оборванном ответе на изменяющий запрос runtime действие не повторяет, форма отправляется один раз, но тот же
  запрос может дойти до сервера повторно (F06, 2026-11-07). Это только обнаруживается зарегистрированной проверкой.
- Значения слотов, в том числе секретные, не попадают в журнал Browser Use (#23, F12): `text_dispatch` поднимает
  логгер `browser_use` до WARNING и отказывает с `adapter_contract_unsupported`, если сессия всё ещё пишет INFO.
  Побочный эффект: после первого введённого текста остальные INFO-строки Browser Use (навигация, вкладки) в этом
  процессе в stderr не попадают; их шаги есть в трассе попытки. Не проверено: путь V0.5 `FixtureBrowser` (через него
  печатает Task API) идёт через ту же защиту, но его тесты с настоящим браузером требуют Linux с Chrome и с этой
  защитой не запускались; утечка строки `Typed` в `stderr.log` попытки Task API и в stderr сервиса сессий известна
  только по коду, запуском не воспроизводилась.
- Граница живучести закрытия (#24, F05, раздел 9): если закрытие провайдера или драйвера зависает после конца цикла,
  результат приходит не позднее 8 с после входа в закрытие (5 с сбор, затем завершение процессов браузера, 2 с на
  сбор), а сессия, которую убил сторож, продолжению не передаётся. Не ограничено: закрытие на пути помощи LLM
  (`start_assist` / `_assist_close`) идёт в потоке вызывающего без сторожа; зависание `provider.close()` проходит тем
  же путём, но отдельного теста не имеет.
- Fixture оценки и общий Browser Core имеют разную область доказательства:
  серверные fixture свидетельства не подтверждают constraints произвольного сайта.

## Покрытие инвариантов

| INV | Текущий уровень |
|---|---|
| 01, 03, 07 | CLI/routing работают без Pi; routing отделён от экспериментального браузерного `run`, общий исполнитель задач отсутствует |
| 04, 13 | Routing-фильтрация и проверки ответа; runtime дополнительно проверяет fixture permissions, но полный adapter/policy contract не подтверждён |
| 06, 08–11 | В коде есть TextSlots, обязательный completion gate, dispatch/cancel/budget guards и scoped fixture ownership; это частичные механизмы, не доказательство полного соответствия. Обычный путь сохраняет unknown constraints |
| 14 | Routing-трасса и экспериментальные `result.json`, `trace.jsonl`, `evidence.jsonl`; полный audit contract и очистка логов обычного исполнения не подтверждены |
| 16 | Routing измерен в V0.3/V0.3b; есть ограниченные V0.4 browser-прогоны и V0.5 smoke. Приёмочная матрица качества выполнения V0.5 не завершена, стоимость модели там не измерена. В V0.6 M5 ([отчёт](research/V0.6-M5-results-2026-11-06.md)) измерены доля подтверждённых заданий, время и стоимость трёх режимов на реальных сайтах; стоимость L и J1 там нижние границы |
| 02, 05, 12, 15 | Требования к целевой системе; соответствие execution-путей не подтверждено |

## Аудит документации

Вход для работающего агента — [AGENTS](../AGENTS.md) и
[CURRENT_DIRECTION](CURRENT_DIRECTION.md). [Карта документов](README.md)
разделяет текущие требования, факты реализации и датированные свидетельства.
Исторические отчёты сохраняются; их старые рекомендации не переопределяют
текущий порядок разработки.

Обновляйте этот файл при изменении состояния этапа: дата, кодовая база,
что реализовано, какой проверкой подтверждено и какой gate ещё открыт.


## Windows Workbench preview (2026-12-29)

M3 operator entry point: `reflexmesh.workbench` (Tk GUI), per-user configuration
with optional Windows DPAPI key storage, installer build recipe and Windows
candidate acceptance runner. UI submits the existing BrowserTask to the
existing CLI/SessionService, not a separate action loop. Attached model
consent is explicit and not persisted. Source gate tests cover environment,
argument construction, settings, tab selection, invalidation of the local
acceptance marker, contract parsing, and rejection of skipped checks.
Packaged SOH provenance is read from direct VCS installation metadata
instead of requiring Git on the user's machine.

Linux source check: 11 Workbench tests (10 passed, one real DPAPI test
skipped); broad browser tests: 263 run, 130 passed, 128 skipped,
5 errors because AF_UNIX sockets are blocked in this environment.
No Windows installer build, actual Windows GUI, live provider, mounted
browser or government portal is certified by these source checks.
[Build/acceptance guide](guides/windows-workbench.md).

Windows workflow run [52597606271](https://github.com/AndrewMoryakov/ReflexMesh/actions/runs/52597606271)
was blocked before job startup: GitHub run annotation says the account is
locked due to a billing issue. No setup artifact was created. Local Windows
build and installed acceptance use the same build/verification scripts;
these remain pending on a Windows machine.

## M3 Session safety candidate (2026-12-30)

Source changes on `feat/windows-session-safety` over Workbench 8aa3eaa:
operator grant (origin, permission, browser identity, expiry), external LLM
assistance refused in attached sessions, persistent admission by task_id,
shutdown admission fence, Windows Job Object with bootstrap barrier. The
old `feat/windows-agent` engine is not imported. See [ADR-0004](architecture/ADR-0004-session-authority-and-admission.md).

Deterministic Linux checks: 173 collected, 118 passed, 55 skipped, zero
failures (new safety tests include concurrent/restart duplicate admission,
ledger failure, grant scope and shutdown). Native Windows Job Object, installed
service/browser gates and real sites NOT RUN. The installed acceptance now
includes the new gates and an attempted duplicate submit on the synthetic site.
One-action operator approval, backend background effects, post-handoff download
verification and safe upgrades are still open. No readiness promotion.

## M3 Action approvals candidate (2026-12-30)

Follow-up over `feat/windows-session-safety` 9087e8d: Workbench starts both
managed modes with a separate in-memory operator key and approval broker
(ask/basic, one-use/exact remembered permission, deny/expiry/revoke).
Approvals are bound to live prepared targets, rechecked after waiting and
consumed before gate commit; they do not prove external effects. Legacy
CLI/embedding without broker has the earlier task grant semantics. See
[ADR-0004](architecture/ADR-0004-session-authority-and-admission.md).

Guarded pinned Browser Use source removes automatic JS confirm acceptance,
corrective navigation/close and blank-tab recovery callbacks in managed
sessions; borrowed detach checks the original WebSocket CLOSED state and
restores the default download policy. Chain-owned downloads are inspectable
from a final detached attempt after handoff. Workbench shows pending approvals
and metadata-only history. Exact behavior of Browser Use inside one driver
command, third-party scripts, network effects and ability of arbitrary
same-user processes to bypass this application are not secured by the broker.

Source regression: 240 collected, 138 passed, 102 skipped, zero failures.
Includes 14 action approval/guard tests, negative cross-chain artifact paths,
and Workbench mode/history tests. Command: `PYTHONPATH=src:tests python -m
unittest test_v06_action_approval test_v06_browser_download
test_v06_session_safety test_windows_workbench test_v06_browser_attachment
test_v06_browser_contract test_v06_browser_control test_v06_browser_handoff
test_v06_browser_portability test_v06_browser_providers test_v06_cli_plumbing
test_v06_browser_real -q`. No real Chromium/backend packages, Windows DPAPI,
Job, installed service/GUI or real portal were exercised. New installed gate
requires synthetic denied save with zero business writes, exactly one approved
save, rejection of agent-side approval, no automatic JS confirm acceptance
after the real dialog is reached, and approved fixture export. Native local
acceptance/actual EXE, managed browser capture/detach and safe upgrades are
still open; no readiness promotion.

## M3 Windows build evidence candidate (2026-12-30)

Follow-up over `feat/windows-action-permissions` d998c76: each build reserves a
fresh output directory, the local helper checks for an existing installation
before building, and installed acceptance checks the candidate checksum and
full source commit in the installed manifest. A checksum-bound JSON receipt is
written only after CLI, GUI smoke, DPAPI, the no-skip browser gate (including
3 repetitions of both attachment cases), and uninstall succeed; the EXE is
hashed again before publication. This is unsigned local evidence, not a
clean-machine or production readiness guarantee. CI layout is aligned but CI
was not run. Linux regression of the preceding 240 checks plus two new
fresh-output tests: 242 collected, 140 passed, 102 skipped, zero failures.
PowerShell, native installer, real providers and the portal remain untested;
safe upgrade/migration is not implemented.

## M3 Package A — runtime hardening candidate (2026-12-31)

Follow-up over `feat/windows-build-acceptance` f66db49. Managed Browser Use
session recovery and tab switches are fenced by explicit target authority;
known task-secret representations are scrubbed before model-bound compiler
and history output, with unsafe/foreign frame summaries withheld. This is
not general PII filtering or an arbitrary website/network effect sandbox.
Effective continuation budgets are cumulative and cannot increase; stale
and competing revisions are refused without corrupting chain identity.
A separate chain-finalization receipt allows inspection of retained
downloads after verified detach without rewriting historical results or
asserting server effects. CLI and IPC share strict JSON parsing, including
duplicate keys, non-finite numbers, UTF-8 and payload limits.

Targeted Linux regression with pinned SystemOneHarness and Browser Use:
32 collected, 32 passed, no skips. Full source suite: 954 collected,
836 passed, 113 skipped, 5 errors, zero assertion failures (211 s).
All five errors are `test_v06_browser_service.Protocol` setup failures
from the execution sandbox refusing AF_UNIX sockets (EPERM).
Pinned backend boundary tests use simulated CDP; native Chromium, Windows
installer/service/GUI and live model/portal acceptance were not run.
The installed no-skip acceptance includes all three hardening modules
and a real synthetic retained-export/cancel/inspect attachment scenario
repeated with the other attachment gates. No readiness promotion.
Package B (installer integrity, upgrades and clean-machine native acceptance)
and real portal validation remain open.

## M3 Package B — Windows product hardening candidate (2026-12-31)

Follow-up over `feat/runtime-hardening` 17e1285 (PR #36). Build emits a
strict complete immutable payload inventory and the manifest SHA-256
sidecar; exact EXE/manifest/inventory identity is required for installed
acceptance. Trusted PowerShell verifies installed bytes independently of
the candidate Python before and after runtime gates. Workbench verifies
the inventory in its worker before a managed service, dedicated browser,
key check or model demo and pre/post device acceptance. Python launchers
suppress generated bytecode. Transitive dependencies are recorded, not
locked; sidecars and receipts do not authenticate the publisher.

The Inno setup candidate refuses registered installs, nonempty/unsafe
destinations, system/data overlap and linked paths; uninstaller refuses
unsafe program trees. Supported preview replacement is explicit uninstall
then verified fresh install, retaining separate data. No forced close,
automatic migration or in-place version mixing. Native gate now checks
negative destinations and tamper, then same-candidate reinstall retaining
synthetic DPAPI settings, durable admitted-unknown task and profile/export
files. A separate clean-VM run accepts the same EXE without external build
tools; PATH checks alone are not evidence of a pristine machine.

Linux targeted checks with pinned SOH/Browser Use: 67 collected, 66 passed,
1 skipped (Windows DPAPI). Combined relevant regression on the integrated
candidate: 295 collected, 205 passed, 90 skipped, zero failures (11.6 s).
Includes the inventory/tamper, packaging, Workbench, static installer
policy, real SQLite + simulated DPAPI upgrade probe, and package A tests.
The attempted full-suite run was interrupted by environment restart before
a usable result; do not treat the prior package A full run as a B result.
PowerShell/Inno compilation, actual EXE, clean-machine/replacement/native
DPAPI/Job/Chromium and cross-version migration tests NOT RUN. Real portal
and cloud model NOT RUN. No readiness promotion; package C remains blocked
on native acceptance. See the Workbench guide for the build/acceptance
commands.

## Linux attach: выгрузка файла (2027-01-01)

Поверх пакета B (219bf22). Attach-путь сообщает модели решений, что браузер
сохранил файл за эту попытку: `observation.downloads` добавляется только в
запрос к провайдеру (число, расширения из закрытого списка, признак
незавершённой загрузки, без имён). До правки три прогона настоящего Jev на
синтетической странице со ссылкой на выписку заканчивались
`needs_handoff/no_progress`: после скачивания страница не менялась. После
правки на такой же странице два прогона дали click, finish.

Проверено на Linux с Google Chrome 159 (sandbox on): полный набор 975 тестов,
одна ошибка, та же что без правки (`test_v05_real_browser`, setUpClass
`ownership_unavailable`), 4 пропуска. Синтетический сайт из 16 сценариев (вне
репозитория), окно на виртуальном дисплее, настоящий Jev: 16/16, 38 вызовов;
на странице входа и там, где нужного документа нет, модель передала управление
человеку, посторонние опасные кнопки не нажаты. Один прогон на сценарий.
В этих прогонах профиль скачивал PDF вместо показа и OptimizationHints был
отключён (см. руководство).

Не проверено: настоящий сайт и портал, обычное окно на рабочем столе
оператора, браузерные прогоны этой правки на Windows. `completed` по-прежнему
не выставляется: attach заканчивается `incomplete/verification_unknown`.

## Переполненное наблюдение: таблицы (2027-01-02)

Найдено на синтетической странице: после таблицы из 60 операций ссылка на
выписку не предлагалась ни script, ни модели. Browser Use перечисляет ячейки и
строки таблицы наравне со ссылками (401 кандидат, из них ссылок 101), harness
берёт первые 200 по порядку страницы. Прокрутка не помогала, пока те же ячейки
оставались в пределах экрана; наблюдение при этом честно сообщало
`control_limit`.

Теперь harness размечает до 2000 узлов, а adapter оставляет 200: сверх предела
первыми уходят пустые ячейки и строки. Страницы до 200 элементов не меняются.

Настоящий Jev на той же таблице из 60 строк (один прогон, предел 4 вызова)
ссылку не нажал: четыре раза выбрал прокрутку и передал управление. Ссылка
была среди вариантов, но в тексте страницы её не было: модель получает первые
8 000 символов от начала, и после прокрутки ссылка там не появляется (проверено
script-прогоном с записью запросов). Провайдер chat с моделью Claude Sonnet на
той же странице нажал ссылку первым вызовом (один прогон), значит вариантов там
достаточно, и одним обрезанным текстом неудача Jev не объясняется; причина не
установлена. Тем же провайдером на публичном списке из 200 строк, где 113 ссылок
называются одинаково, скачаны формы за 2015 (строка 12) и за 1975 год (строка 52,
две прокрутки), по одному прогону.

Остаётся: если самих кнопок и ссылок больше 200, дальние по порядку по-прежнему
не предлагаются; на очень длинной странице элемент дальше примерно экрана вниз
появляется только после прокрутки (Browser Use перечисляет лишь то, что рядом
с окном: на таблице из 600 строк около 500 узлов); текст наблюдения обрезается на 8 000 символов.
