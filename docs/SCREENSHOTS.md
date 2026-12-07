# Скриншоты интерфейса / UI screenshots

Снимки текущего интерфейса сделаны в Chromium на изолированном локальном экземпляре с демонстрационными доменами `example.com`. Angie и worker не запускаются: очередь операций, неизвестная доступность backend и отсутствие загруженного PEM отражают состояние этого экземпляра. Формы SSL показаны до сохранения; обращения к DNS-провайдеру и выпуск сертификата не выполняются.

The screenshots show the real UI with disposable example data. No Angie or worker is running: operations are queued, backend availability is unknown and the example certificate has no uploaded PEM. The SSL form is shown before saving; no DNS requests or certificate issuance take place.

Настольные снимки: 1440 × 1000; мобильные: 390 × 844. Изображения входят в wheel/Docker вместе со встроенным руководством. Нажмите на изображение, чтобы открыть его в полном размере.

| Экран / Screen | Русский | English |
|---|---|---|
| Обзор / Dashboard | [![Обзор ресурсов и операций](../src/apm/static/screenshots/ru/dashboard.png)](../src/apm/static/screenshots/ru/dashboard.png) | [![Resource and operation overview](../src/apm/static/screenshots/en/dashboard.png)](../src/apm/static/screenshots/en/dashboard.png) |
| Прокси-хосты / Proxy hosts | [![Список прокси-хостов](../src/apm/static/screenshots/ru/proxy-hosts.png)](../src/apm/static/screenshots/ru/proxy-hosts.png) | [![Proxy host list](../src/apm/static/screenshots/en/proxy-hosts.png)](../src/apm/static/screenshots/en/proxy-hosts.png) |
| Создание хоста / Create host | [![Основные параметры прокси-хоста](../src/apm/static/screenshots/ru/create-host.png)](../src/apm/static/screenshots/ru/create-host.png) | [![Proxy host details](../src/apm/static/screenshots/en/create-host.png)](../src/apm/static/screenshots/en/create-host.png) |
| Справка у поля / Field help | [![Справка об адресе backend](../src/apm/static/screenshots/ru/proxy-help.png)](../src/apm/static/screenshots/ru/proxy-help.png) | [![Backend address help](../src/apm/static/screenshots/en/proxy-help.png)](../src/apm/static/screenshots/en/proxy-help.png) |
| SSL / DNS-01 | [![Настройка нового сертификата через DNS-01](../src/apm/static/screenshots/ru/proxy-ssl.png)](../src/apm/static/screenshots/ru/proxy-ssl.png) | [![Request a certificate with DNS-01](../src/apm/static/screenshots/en/proxy-ssl.png)](../src/apm/static/screenshots/en/proxy-ssl.png) |
| Статика / Static sites | [![Создание статического сайта](../src/apm/static/screenshots/ru/sites.png)](../src/apm/static/screenshots/ru/sites.png) | [![Create a static site](../src/apm/static/screenshots/en/sites.png)](../src/apm/static/screenshots/en/sites.png) |
| Сертификаты / Certificates | [![Список сертификатов до загрузки PEM](../src/apm/static/screenshots/ru/certificates.png)](../src/apm/static/screenshots/ru/certificates.png) | [![Certificate list before PEM upload](../src/apm/static/screenshots/en/certificates.png)](../src/apm/static/screenshots/en/certificates.png) |
| Руководство / Documentation | [![Оглавление встроенного руководства](../src/apm/static/screenshots/ru/documentation.png)](../src/apm/static/screenshots/ru/documentation.png) | [![Packaged guide contents](../src/apm/static/screenshots/en/documentation.png)](../src/apm/static/screenshots/en/documentation.png) |
| Мобильная тёмная тема / Mobile dark theme | [![Обзор на телефоне в тёмной теме](../src/apm/static/screenshots/ru/mobile-dark.png)](../src/apm/static/screenshots/ru/mobile-dark.png) | [![Mobile dashboard in dark theme](../src/apm/static/screenshots/en/mobile-dark.png)](../src/apm/static/screenshots/en/mobile-dark.png) |

## Обновление / Regeneration

Из корня репозитория / From the repository root:

```sh
uv sync --frozen --group dev --no-editable
uv run --frozen --no-sync playwright install chromium
PYTHONPATH=src uv run --frozen --no-sync python scripts/capture_screenshots.py
```

Сценарий сам запускает сервер на свободном loopback-порту, создаёт временную БД и случайный пароль, снимает обе локализации и удаляет временные данные после завершения. Существующий каталог `data` не используется. По умолчанию PNG сохраняются в `src/apm/static/screenshots/{ru,en}`; `--output PATH` меняет каталог, `--browser-executable PATH` позволяет использовать установленный Chromium или Chrome. После изменения интерфейса проверьте снимки визуально.

The script starts a loopback server on an available port, creates a temporary database and a random password, captures both languages and removes temporary data on exit. It leaves the existing `data` directory untouched. `--output PATH` changes the destination; `--browser-executable PATH` selects an installed Chromium or Chrome. Visually inspect regenerated screenshots after UI changes.

[Документация проекта](README.md) · [Руководство RU](../src/apm/documentation/ru/index.md) · [English guide](../src/apm/documentation/en/index.md)
