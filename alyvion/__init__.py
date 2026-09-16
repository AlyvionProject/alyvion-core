"""Alyvion Core — прототип на Python.

Пакет содержит:
    config.py    — настройки
    store.py     — доступ к данным (явный SQL)
    gateway.py   — gRPC-сервер для агентов
    web.py       — панель оператора на FastAPI + htmx
    main.py      — точка входа: поднимает оба сервера в одном процессе
    schema.sql   — схема базы данных
    pb/          — сгенерированный из proto код контракта
"""
