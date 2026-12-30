# ADR-0004 — Полномочия и допуск задач сессии (2026-12-30)

Статус: кандидат M3; Windows приёмка открыта.

## Решение

- BrowserTask выбирается агентом, но не расширяет отдельный SessionGrant оператора.
  Для attached serve grant фиксирует origins, permissions, browser identity и срок.
  Разрешение на наблюдения выбранному провайдеру не разрешает внешнюю LLM assistance.
- task_id — идентичность логической операции. Допуск в SQLite фиксируется до
  исполнения; повтор с новой ревизией также не создаёт цепочку. Смена ревизии — resume.
  Сбой не удаляет допуск. Scope долговечности — один ledger; Workbench использует
  общий ledger между своими сессиями. Раздельные одноразовые run не дедуплицируются.
- Shutdown закрывает допуск и запрашивает отмену по существующему gate.
  Workbench запускает только принадлежащий ему service под Windows Job Object;
  bootstrap ждёт присоединения, операторский браузер остаётся за пределами Job.
- Из старой Windows Agent ветки повторно используются подход Job Object и тестовые
  сценарии; второй runtime, эвристическое полное доверие, HTTP control plane не переносим.

- Workbench (как fresh, так и attached) запускает сервис с отдельным
  режимом подтверждений. Операторский ключ случайный, передаётся по
  bootstrap stdin после присоединения Job, не в аргументах, env, service.addr
  или результате. Agent IPC не получает pending IDs/детали и не может
  принять решение без ключа. Это разделение интерфейсов, не OS sandbox.
- Режим **ask**: наблюдение, wait и scroll автоматически в пределах BrowserTask;
  прочие dispatch требуют решения. **basic** добавляет структурно обычные
  same-origin ссылки (без query/fragment, download, form/inline handlers,
  подозрительных признаков) и обычные не-secret searchbox-поля. Это ограниченный
  класс, не эвристический trust-all; GET и JS могут иметь неизвестный эффект.
  Form submit, неизвестные кнопки, секреты, переходы по истории/новые вкладки
  и bootstrap/reopen требуют подтверждения один раз. Для обычной ссылки,
  несекретного поля или select возможен explicit always: exact origin/page,
  browser/chain, document/element/operation/target/value (для ввода/выбора
  также наблюдаемый контекст). Правило в RAM, не переносится между сервисами.
  Нестандартные или неизвестные операции нельзя запомнить.
- Pending approval имеет случайный ID, максимум 120 с и не продлевает
  deadline/grant. После ответа повторная live-проверка, сравнение отпечатка
  и одноразовый permit проверяются перед тем же commit_dispatch; cancel,
  timeout, revocation, stale target не дают права на действие. Правило
  устанавливается только после принятого gate commit. Сброс отзывает
  pending и rules; режим запуска сохраняется.
- В managed runtime отключены фоновые PopupsWatchdog auto-OK, corrective
  SecurityWatchdog redirect/close и AboutBlankWatchdog tab recovery/overlay
  из закреплённого backend до подключения; проверка pre-navigation сохранена,
  обнаружение чужого origin не превращается в сетевой sandbox. Нативный
  confirm остаётся для оператора, не принимается runtime. При detach
  восстанавливается default CDP download policy (предыдущее override
  недоступно для чтения) и проверяется состояние исходного WebSocket.
  Неопределённый detach оставляет lease в quarantine.
- Attached chain хранит downloads в своём каталоге, final detached result
  несёт scope chain/session; инспектор принимает только прямой дочерний путь
  соответствующей цепочки. Источник документа и серверный эффект unknown.

## Границы

Нет exactly-once на внешнем сайте, восстановления цепочки после падения,
защиты от злонамеренного процесса той же учётной записи, полной сетевой
изоляции origin или доказательства семантической безопасности обычной ссылки,
поиска или remembered поля. Сайт и backend могут иметь эффекты внутри команды.
Legacy CLI/embedding без Workbench approval broker остаются task-grant режимом;
не считать их Workbench-режимом с отдельным оператором.
Допуск не доказывает результат. Для настоящего аккаунта нужны отдельные gates.
