# skills

Скилы Casefile для агентов в формате agentskills.io; их отдают и плагин (ветка `plugin`), и MCP-сервер
(ресурсы `skill://…`). У каталогов скилов своих карт нет: всё, что в них лежит, уезжает агенту.
Формат файлов сверяют `tests/test_skill_file.py`, `tests/test_skill_setup_file.py` и `tests/test_skill_search_file.py`.

## Папки
- `casefile-setup/` — скил `casefile-setup`: как подключить Casefile там, где агент работает; срабатывает сам, только когда инструментов Casefile нет или они отвечают 401; в ZIP для каталога OpenAI его нет
- `casefile-search/` — скил `casefile-search`: поиск и отбор — язык `query` у `search_tasks` и у чтения дела (поля задач и записей, операторы, даты, ошибки), порядок, страницы и курсоры, обрезка и чем дочитать; формат сверяет `tests/test_skill_search_file.py`, примеры он исполняет на живом MCP
- `casefile/` — скил `casefile`: как вести задачу через MCP Casefile — шаги цикла, проверки между ними, передача хода, примеры вызовов
