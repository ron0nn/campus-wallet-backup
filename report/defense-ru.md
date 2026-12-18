# Campus Wallet • 10 минут на защиту

Открой Docker Desktop в режиме Linux containers и PowerShell. Вставь блок один раз в начале сеанса. Запускай проект заранее. Конфигурация Final хранится в локальном файле .env.final. Доступ к экрану с секретами на защите не нужен.

```powershell
Set-Location 'C:\Users\mineA\Documents\ChatGPT\Anyone\campus-wallet-backup'
function Start-WalletDemo { powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File scripts/final.ps1 @args }
Start-WalletDemo Start
Start-WalletDemo Status
git rev-parse 'final-release^{commit}'
```

Работай в одном окне. Для новой репетиции начинай с Accounts. Для демонстрации лучше проводить операции по одной. При каждом запуске Accounts создаются три новых учебных счёта. Сохрани текущие ID до окончания сценария. Сумма всех балансов после создания новых счетов вырастет. При переводах между существующими счетами она сохраняется.

## 0–1 минута • запуск и архитектура

Открой http://127.0.0.1:15433 и вкладку Nodes. Покажи три узла и RUN_ID из Status. Список API доступен на http://127.0.0.1:8000/docs.

> This is my local Campus Wallet deployment. FastAPI accepts payments. YugabyteDB stores balances, the ledger and file metadata. Two workers generate and verify receipts in MinIO. All seven services run on one laptop.

## 1–3 минуты • перевод

```powershell
Start-WalletDemo Accounts
Start-WalletDemo Pay
```

Покажи 1000 и 100, затем 975 и 125. Найди transfer_id, DEBIT и CREDIT. Обе записи относятся к одному платежу. Новый счёт с 100 кредитами пригодится в Race. В момент ответа квитанция может быть ещё в очереди.

> I moved 25 credits from Aron to Mira. Both balances and both journal entries changed in one transaction. The journal records a debit for the sender and an equal credit for the receiver. If an operation fails before commit, the database rolls back the transaction.

## 3–4 минуты • защита от повторного списания

```powershell
Start-WalletDemo Repeat
```

Покажи HTTP 200, тот же transfer_id, прежние 975 и 125. По просьбе преподавателя выполни один раз `Start-WalletDemo Race` после Repeat. Третий счёт пытается одновременно отправить по 80 двум получателям. У него остаётся 20, а у победившего получателя прибавится 80.

> A retry with the same idempotency key returns the existing transfer. For two different payments the database locks the account rows and checks the current balance. Only one of the two competing withdrawals can succeed.

## 4–6 минут • квитанция

```powershell
Start-WalletDemo Receipt
```

Покажи RUN_ID, сумму, ID перевода, журнал, два ключа MinIO и SHA-256. Worker создаёт JSON после коммита. Адрес и содержимое квитанции определяются данными перевода. При повторе worker создаст тот же документ.

> The database commits a pending receipt with the payment. A worker creates the JSON later and checks the stored backup against the catalogue hash. The receipt contains the same two ledger entries as the payment.

## 6–7 минут • потеря и восстановление

```powershell
Start-WalletDemo Lose
Start-WalletDemo Restore
```

Lose удаляет оригинал текущей квитанции после проверки резервной копии. Оригинал возвращает 404, копия 200. При восстановлении покажи RESTORED, одинаковые SHA-256 и bytes_equal_to_backup. Для новой демонстрации потери начни новый перевод с Accounts.

> The original object is gone. The catalogue still tells us where the verified backup is. I restored the receipt under a separate key and compared the downloaded bytes with the backup.

## 7–9 минут • сбои

```powershell
Start-WalletDemo Leaders
Start-WalletDemo Audit
```

Покажи evidence/final/Lease.txt, tablet-before.png, tablet-one-down.png и quorum.txt. В дашборде выбери Databases → YSQL → yugabyte → ledger_entries. Текущий лидер после восстановления может отличаться от исторического. В Audit покажи пустой invalid_journals. Пока worker обрабатывают очередь, verified_receipts может отставать.

> Worker 1 stopped before finishing its job. Worker 2 reclaimed it after the lease expired and verified the backup on attempt two. With one database node down, the ledger tablet elected a new leader. With two nodes down, the payment returned 503. After recovery, I found zero transfers for that key.

## 9–10 минут • тесты и вывод

Покажи слайд с графиком и результаты Test.txt. Если попросят повторить тесты, запусти `Start-WalletDemo Test`. Для нового опыта с обработчиками используй `Start-WalletDemo Lease`. Для проверки нагрузки после создания и пополнения учебных счетов используй `Start-WalletDemo Load -Clients 5`. Для сверки результатов после завершения очереди снова вызови Audit.

> The test suite covers duplicate payments, competing withdrawals, invalid uploads and recovery. The load test measures HTTP responses, while a separate audit checks the completed receipts. All replicas and both object copies share one machine. Losing that machine remains a risk.

## Если попросят показать SQL

```powershell
$demo = Get-Content .final-session.json -Raw | ConvertFrom-Json
$sql = "SELECT t.transfer_id, t.amount, l.direction, l.account_id, f.status AS receipt, j.status AS backup FROM transfers t JOIN ledger_entries l USING(transfer_id) JOIN files f USING(transfer_id) JOIN backup_jobs j USING(file_id) WHERE t.transfer_id='$($demo.transfer)'"
docker compose --env-file .env.final --profile cluster exec -T yb1 bin/ysqlsh -h yb1 -x -c $sql
```

Две строки показывают один перевод со списанием и зачислением. Для отдельного опыта отказа одного узла используй следующие команды по одной, когда запущены все три узла. После наблюдения сразу верни yb2 и дождись трёх рабочих узлов. Для опыта с двумя узлами на обычной защите используй сохранённые результаты.

```powershell
docker compose --env-file .env.final --profile cluster stop yb2
Start-WalletDemo Leaders
docker compose --env-file .env.final --profile cluster start yb2
Start-WalletDemo Status
```

## Что открыть в коде

- app/main.py — transfer, post_transfer и replay_transfer. Найди блокировку FOR UPDATE, проверку суммы, запись двух строк журнала и commit.
- app/worker.py — generate_one_receipt, claim_job, process_job. Найди условие lease_until и проверку worker_id.
- scripts/simulate_loss.py — проверяет принадлежность объекта запуску, статус, размер и хеш перед удалением.
- scripts/final.py — сценарий вызывает API, читает MinIO и сверяет SQL. Функция audit ищет в том числе переводы без записей журнала.
- tests/test_integration.py — test_concurrent_last_balance запускает две попытки одновременно через Barrier.
- docker-compose.yml — профиль cluster, локальные порты и тома.

На вопрос о помощи ИИ расскажи, какие части подготовлены с Codex и что ты проверил лично. Продемонстрируй команды сам. Для тренировки объясни, что изменится при двух конкурентных платежах по 60 со счёта со 100 кредитами.

## После защиты

```powershell
Start-WalletDemo Stop
```

Эта команда сохраняет данные в именованных томах.
