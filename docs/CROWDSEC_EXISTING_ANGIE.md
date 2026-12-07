# CrowdSec и AppSec с существующим системным Angie

Инструкция для варианта B: Angie и CrowdSec работают как системные службы на одном Linux-хосте, manager/worker APM — в Docker, агент APM — рядом с Angie. Базовая установка APM описана в [EXISTING_ANGIE.md](EXISTING_ANGIE.md). Здесь описана настройка защиты сайтов и SSH, выполненная 30 октября 2026 года.

Проверенная установка: Ubuntu 26.04.1 LTS, Angie OSS 1.12.4, CrowdSec 1.8.2, `crowdsec-firewall-bouncer-nftables` 0.0.36. На сервере `192.168.1.100` исходники APM находятся в `/srv/apm-test`, данные — в `/srv/apm`, Lua-интеграция — в `/opt/apm/lua`. При другой установке измените каталог исходников и данных; пути Lua ниже используются текущим compiler APM независимо от расположения checkout.

## 1. Компоненты и адреса

| Компонент | Назначение | Адрес в проверенной установке |
|---|---|---|
| `crowdsec.service` | Анализ SSH/access logs, решения и AppSec | На хосте Angie |
| LAPI | Решения для bouncer | `http://127.0.0.1:8080` |
| AppSec | Проверка HTTP-запросов | `http://127.0.0.1:7422` |
| Метрики CrowdSec | Источники, парсеры, правила, обращения bouncer | `http://127.0.0.1:6060/metrics` |
| Bouncer APM | Проверка LAPI/AppSec внутри HTTP Lua Angie | Профиль в панели APM |
| Firewall bouncer | Блокировка IP на уровне nftables, в том числе для SSH | `crowdsec-firewall-bouncer.service` |

Angie работает на хосте, поэтому loopback в профиле относится к тому же серверу CrowdSec. Доступ из контейнеров manager/worker к LAPI для этой интеграции не требуется. Порты 8080, 7422 и 6060 остаются локальными. `compose.extended.yaml` в варианте B не используется; отдельный `crowdsec-nginx-bouncer` для сайтов APM не устанавливается.

Перед началом сохраните копии изменяемых конфигураций и проверьте:

```sh
cscli version
dpkg-query -s crowdsec | sed -n '/^Status:/p; /^Version:/p'
systemctl is-active angie apm-agent crowdsec
sudo ss -lntp
```

При новой установке Engine используйте [официальную инструкцию Linux](https://docs.crowdsec.net/u/getting_started/installation/linux/). Наличие работающей службы ещё не означает, что пакет завершил настройку: при `Status: install ok half-configured` сначала выполните [восстановление пакета](#package-recovery).

## 2. Проверить сеть и выбрать набор правил

Конфигурации Hub и дополнительные файлы правил скачиваются с разных серверов. Проверяйте их отдельно:

```sh
curl -sS --connect-timeout 5 --max-time 12 -o /dev/null -w 'version: %{http_code}\n' https://version.crowdsec.net/latest
curl -sS --connect-timeout 5 --max-time 12 -o /dev/null -w 'hub: %{http_code}\n' https://cdn-hub.crowdsec.net/crowdsecurity/master/.index.json
curl -sS --connect-timeout 5 --max-time 12 -o /dev/null -w 'data: %{http_code}\n' https://hub-data.crowdsec.net/web/bad_user_agents.regex.txt
```

На проверенном сервере Hub и исходники GitHub доступны, но `version.crowdsec.net` и `hub-data.crowdsec.net` завершают соединение по тайм-ауту. Причина ограничения сети не установлена. Обновление самого пакета CrowdSec её не устранило.

### Если недоступен сервер версий

В `/etc/crowdsec/config.yaml.local` добавьте или измените только эту настройку, сохранив остальные локальные переопределения:

```yaml
cscli:
  hub_branch: master
```

Явно заданная ветка пропускает запрос к серверу версий. В проверенной установке CrowdSec 1.8.2 использована `master`; для другого выпуска выберите совместимую ветку. Это закрепление необходимо пересмотреть при обслуживании Engine. Разовый эквивалент — `sudo cscli hub update --branch master`.

Переопределение ветки не меняет адреса дополнительных файлов в правилах. Поэтому оно устранило первую ошибку, но установка полной коллекции nginx затем остановилась на `hub-data.crowdsec.net/web/bad_user_agents.regex.txt`.

### Если все серверы доступны

Используйте обычный набор коллекций:

```sh
sudo cscli hub update
sudo cscli collections install crowdsecurity/linux crowdsecurity/sshd crowdsecurity/nginx crowdsecurity/appsec-virtual-patching crowdsecurity/appsec-generic-rules
sudo cscli hub upgrade
```

### Если CDN дополнительных файлов недоступен

На настроенном сервере уже были установлены `crowdsecurity/linux`, `crowdsecurity/sshd`, `crowdsecurity/appsec-virtual-patching` и `crowdsecurity/appsec-generic-rules`, включая необходимые данные. Их сохранили, а для access logs добавили официальные элементы без внешних списков:

```sh
sudo cscli hub update
sudo cscli parsers install crowdsecurity/nginx-logs crowdsecurity/http-logs
sudo cscli scenarios install crowdsecurity/http-probing crowdsecurity/http-generic-bf crowdsecurity/http-crawl-non_statics
```

Этот набор обнаруживает сканирование, HTTP-перебор и агрессивный обход страниц. Полная коллекция `crowdsecurity/nginx`, в том числе проверка User-Agent по внешнему списку, не была установлена. AppSec использует сохранённые коллекции. Такой порядок применён к существующей установке с данными; для чистой машины сначала потребуется получить все зависимости выбранных коллекций.

Файлы правил Hub не редактировались, проверка TLS осталась включённой. Предварительное скачивание списка с GitHub само по себе не исправляет `cscli`: загрузчик продолжает обращаться к CDN для проверки и обновления файла. Глобальный `cscli hub upgrade` по-прежнему может завершиться ошибкой, например при обновлении GeoIP.

## 3. Подготовить HTTP Lua в системном Angie

Нужны совместимые с установленным Angie модули и системные Lua-зависимости. В проверенной установке HTTP Lua и NDK уже были установлены и загружены. Для OSS соответствующие пакеты:

```sh
sudo apt-get install angie-module-ndk angie-module-lua lua-cjson lua-resty-core
```

В main-контексте `/etc/angie/angie.conf` должны быть загружены NDK перед HTTP Lua; существующие строки повторно не добавляйте:

```nginx
load_module modules/ndk_http_module.so;
load_module modules/ngx_http_lua_module.so;
```

APM генерирует `lua_package_path '/opt/apm/lua/?.lua;;'`, shared dictionary и инициализацию bouncer при подключении профиля. Согласуйте их с другими Lua-настройками хоста: APM не объединяет произвольные существующие `init_by_lua*` автоматически.

### Файлы интеграции

| Путь во время работы Angie | Источник в checkout APM |
|---|---|
| `/opt/apm/lua/access.lua` | `src/apm/integrations/access.lua` |
| `/opt/apm/lua/apm.lua` | `src/apm/integrations/apm.lua` |
| `/opt/apm/lua/crowdsec.lua` | `src/apm/integrations/crowdsec/lib/crowdsec.lua` |
| `/opt/apm/lua/plugins/crowdsec/` | `src/apm/integrations/crowdsec/lib/plugins/crowdsec/` |
| `/opt/apm/lua/resty/` | `src/apm/integrations/resty-http/lib/resty/` |
| `/opt/apm/src/apm/integrations/crowdsec/templates/` | `src/apm/integrations/crowdsec/templates/` |

Для новой раскладки скопируйте закреплённые библиотеки из того же checkout, что используется агентом. Здесь указан фактический каталог проверенного сервера:

```sh
APM_SOURCE=/srv/apm-test
sudo install -d -m 755 /opt/apm/lua /opt/apm/src/apm/integrations/crowdsec/templates
sudo install -m 644 "$APM_SOURCE/src/apm/integrations/access.lua" /opt/apm/lua/access.lua
sudo install -m 644 "$APM_SOURCE/src/apm/integrations/apm.lua" /opt/apm/lua/apm.lua
sudo cp -R "$APM_SOURCE/src/apm/integrations/crowdsec/lib/." /opt/apm/lua/
sudo cp -R "$APM_SOURCE/src/apm/integrations/resty-http/lib/." /opt/apm/lua/
sudo install -m 644 "$APM_SOURCE/src/apm/integrations/crowdsec/templates/"*.html /opt/apm/src/apm/integrations/crowdsec/templates/
```

На проверенном сервере библиотеки уже находились в `/opt/apm/lua/lib/`, шаблоны — в `/opt/apm/lua/templates/`. Вместо повторного копирования добавлены ссылки в ожидаемые compiler пути. Для такой существующей раскладки используйте этот вариант; корректные существующие файлы и ссылки сохраняются:

```sh
sudo test -e /opt/apm/lua/crowdsec.lua || sudo ln -s lib/crowdsec.lua /opt/apm/lua/crowdsec.lua
sudo test -e /opt/apm/lua/plugins || sudo ln -s lib/plugins /opt/apm/lua/plugins
sudo test -e /opt/apm/lua/resty || sudo ln -s lib/resty /opt/apm/lua/resty
sudo install -d -m 755 /opt/apm/src/apm/integrations/crowdsec
sudo test -e /opt/apm/src/apm/integrations/crowdsec/templates || sudo ln -s /opt/apm/lua/templates /opt/apm/src/apm/integrations/crowdsec/templates
```

Worker-пользователю `angie` нужен доступ на чтение файлов и проход по каталогам. Ошибки `module 'crowdsec' not found` и загрузки HTML-шаблонов следует исправить до применения профиля к сайтам.

## 4. Включить AppSec и сохранить рабочий сбор SSH-журналов

Создайте `/etc/crowdsec/acquis.d/apm-appsec.yaml`, если AppSec ещё не описан в другом acquisition-файле:

```yaml
source: appsec
name: apm-appsec
listen_addr: 127.0.0.1:7422
appsec_configs:
  - crowdsecurity/appsec-default
labels:
  type: appsec
```

Проверьте конфигурацию перед перезапуском:

```sh
sudo crowdsec -t && sudo systemctl restart crowdsec
sudo systemctl enable crowdsec
sudo systemctl status crowdsec --no-pager
sudo ss -lntp | grep -E ':(8080|7422|6060)[[:space:]]'
sudo cscli appsec-configs list
```

На проверенном сервере штатный `setup.sshd.yaml` уже читал `/var/log/auth.log`, а `setup.linux.yaml` — системные журналы. Эти источники сохранены; повторный источник для того же SSH-журнала не добавлялся. В `sudo cscli metrics` должны появляться строки чтения `/var/log/auth.log` и успешного разбора SSH-событий.

Если SSH пишется только в journald, вместо отсутствующего файлового источника можно использовать отдельный acquisition с фактическим именем службы:

```yaml
source: journalctl
journalctl_filter:
  - _SYSTEMD_UNIT=ssh.service
labels:
  type: syslog
```

Не собирайте одни и те же SSH-события одновременно из journald и его файловой копии.

## 5. Подключить firewall bouncer для SSH

Перед включением IP-блокировки добавьте точный адрес своего административного SSH-клиента в allowlist. В следующем примере замените адрес; имя списка создаётся один раз, при повторной настройке используйте существующий список:

```sh
CROWDSEC_ADMIN_IP=192.168.1.50
sudo cscli allowlists create apm-administration -d 'Exact SSH administration address'
sudo cscli allowlists add apm-administration "$CROWDSEC_ADMIN_IP" -d 'Administration workstation'
```

На проверенной машине используется nftables, включая UFW. Установите официальный пакет после устранения состояния `half-configured`:

```sh
sudo apt-get install crowdsec-firewall-bouncer-nftables
```

Пакет регистрирует собственный bouncer и сохраняет его ключ. В `/etc/crowdsec/bouncers/crowdsec-firewall-bouncer.yaml.local` добавьте локальные настройки, сохранив другие переопределения:

```yaml
api_url: http://127.0.0.1:8080/
mode: nftables
nftables_hooks:
  - input
```

Здесь `input` соответствует трафику к системному Angie и SSH на хосте. Существующие правила UFW не очищались. Для приложений, доступных через Docker forwarding, схему hooks нужно рассматривать отдельно.

```sh
sudo systemctl enable --now crowdsec-firewall-bouncer
sudo systemctl restart crowdsec-firewall-bouncer
sudo systemctl status crowdsec-firewall-bouncer --no-pager
sudo cscli bouncers list
```

Firewall bouncer должен иметь актуальные обращения к LAPI. Сбор SSH-журнала без работающего средства блокировки только создаёт решения.

## 6. Создать ключ и профиль APM

Для APM нужен отдельный ключ bouncer. Если он ещё не создан:

```sh
sudo cscli bouncers add apm-angie
sudo cscli bouncers list
```

Сохраните выданный ключ для поля `api_key`. При выполненной настройке он сохранён локально в `/etc/crowdsec/apm-angie.key`, владелец root, права `0600`. При повторном подключении используйте этот ключ; заново создавать или менять его не требуется:

```sh
sudo cat /etc/crowdsec/apm-angie.key
```

В панели «CrowdSec / AppSec» создайте включённый профиль:

| Поле | Значение |
|---|---|
| Название | `crowdsec-main` |
| `enabled` | `true` |
| `lapi_url` | `http://127.0.0.1:8080` |
| `appsec_url` | `http://127.0.0.1:7422` |
| `appsec` | `true` |
| `observe` | `true` для первого применения; после проверки — `false` |
| `failure_action` | `deny` |
| `captcha_provider` | `off` |
| Секрет `api_key` | Ключ отдельного bouncer APM |

Ключ вводится в «Обновить учётные данные (без чтения)». Один общий профиль используется для всех защищаемых прокси-хостов текущего экземпляра Angie. `observe=true` пропускает обнаруженные атаки, но не отменяет `failure_action=deny` при недоступности защиты.

На первом прокси-хосте откройте «Дополнительно», выберите профиль и включите `request_buffering`. Для больших загрузок и потоковых запросов отдельно проверьте влияние буферизации. Сохраните настройки и дождитесь успешного применения. Сгенерированные файлы `/srv/apm/current/` вручную не редактируются.

## 7. Подключить отдельный access log для CrowdSec

Штатный JSON-журнал APM использует собственный формат и по умолчанию маскирует IP. В дополнительные директивы защищаемого прокси-хоста добавьте:

```nginx
access_log /var/log/angie/crowdsec-access.log combined;
```

В режиме existing текущий compiler уже задаёт штатный `access_log` на уровне server. Дополнительная директива на том же уровне сохраняет его. Если у конкретного location своя настройка логирования, отдельно проверьте запись его запросов в новый журнал.

Подготовьте файл один раз и создайте `/etc/crowdsec/acquis.d/apm-access.yaml`:

```sh
sudo touch /var/log/angie/crowdsec-access.log
sudo chown angie:adm /var/log/angie/crowdsec-access.log
sudo chmod 640 /var/log/angie/crowdsec-access.log
```

```yaml
source: file
filenames:
  - /var/log/angie/crowdsec-access.log
labels:
  type: nginx
```

```sh
sudo crowdsec -t && sudo systemctl restart crowdsec
sudo cscli metrics
```

Проверяйте и чтение файла, и успешный разбор `crowdsecurity/nginx-logs` / `crowdsecurity/http-logs`. Рост только счётчика acquisition не доказывает работу парсеров.

На проверенном сервере `/etc/logrotate.d/angie` уже покрывает `/var/log/angie/*.log`, поэтому второе правило для нового файла не добавлялось. Убедитесь, что ваша ротация покрывает журнал и переоткрывает файлы Angie; при добавлении отдельного правила исключите пересечение с существующим glob.

## 8. Проверить сайт и включить блокировку

Сначала оставьте `observe=true`. Для проверки доступности используйте обычный GET: проверенный backend возвращает `501` на HEAD, хотя GET `/` работает нормально.

```sh
SITE=px.qu3.ru
curl -sS --connect-timeout 5 --max-time 12 -o /dev/null -w 'normal GET: %{http_code}\n' "https://$SITE/"
curl -sS --connect-timeout 5 --max-time 12 -o /dev/null -w 'AppSec detection probe: %{http_code}\n' "https://$SITE/crowdsec-test-NtktlJHV4TfBSK3wvlhiOBnl"
sudo cscli alerts list
sudo cscli metrics
```

В установленном `crowdsecurity/appsec-default` правило `appsec-generic-test` относится к out-of-band: оно подтверждает обнаружение и не обязано блокировать запрос. Ответ backend на этот путь может быть `200`, `404` или другим; на проверенном сайте GET вернул `500`. Подтверждением прохождения через AppSec служит рост счётчика правила или соответствующий alert. Этот тестовый сценарий не создаёт IP-ban.

После успешного обычного запроса выключите `observe` в общем профиле, сохраните и дождитесь успешного применения. Изменение затронет все хосты, использующие этот профиль. Затем проверьте блокировку in-band правила `vpatch-env-access` HEAD-запросом, без получения содержимого `.env`:

```sh
SITE=px.qu3.ru
curl -sS --connect-timeout 5 --max-time 12 -o /dev/null -w 'normal GET: %{http_code}\n' "https://$SITE/"
curl -sS --connect-timeout 5 --max-time 12 -I "https://$SITE/.env"
curl -fsS http://127.0.0.1:6060/metrics | grep -E '^cs_appsec_rule_hits.*vpatch-env-access'
```

Ожидается прежний ответ приложения на обычный запрос, `403` на HEAD `/.env` и увеличение счётчика `crowdsecurity/vpatch-env-access`. Один код `403` без подтверждения правила может быть ответом самого приложения.

Для проверки через локальный Angie на том же хосте используйте `curl --resolve "$SITE:443:127.0.0.1"` с тем же HTTPS-именем. Сертификат проверяется штатно. Отдельно повторите запросы с клиентской машины через обычный DNS. Если перед Angie находится другой reverse proxy, настройте в APM доверенные CIDR по [общему руководству](DEPLOYMENT.md#protection-prerequisites), чтобы в решения попадал реальный IP клиента.

<a id="package-recovery"></a>

## 9. Восстановить пакет после тайм-аута CDN

В выполненной настройке пакет `crowdsec` 1.8.2 остался `half-configured`: его `postinst` безусловно запускал `/usr/bin/cscli hub upgrade` и останавливался на загрузке `GeoLite2-City.mmdb`. Поэтому установка firewall bouncer повторно вызывала ту же ошибку, хотя сам bouncer уже успел установиться.

Следующий приём относится к этому проверенному установщику и существующему рабочему набору данных. До него должны проходить `sudo crowdsec -t`, а в локальном конфиге должна быть выбрана доступная ветка Hub. На время операции исключите параллельные вызовы apt/dpkg.

Временно откладывается только обновление данных Hub; остальные действия `dpkg --configure crowdsec` выполняются штатно. Исходный установщик сохраняется в `/var/backups` и восстанавливается в `finally`. Переменная `CROWDSEC_SETUP_UNATTENDED_DISABLE` на время вызова сохраняет вручную настроенные источники от повторного автообнаружения.

```sh
sudo env CROWDSEC_SETUP_UNATTENDED_DISABLE=1 python3 - <<'PY'
from datetime import datetime
from pathlib import Path
import shutil
import subprocess

state = subprocess.check_output(
    ["dpkg-query", "-W", "-f=${db:Status-Status}", "crowdsec"], text=True
).strip()
if state == "installed":
    print("The crowdsec package is already configured")
    raise SystemExit(0)

postinst = Path("/var/lib/dpkg/info/crowdsec.postinst")
original = postinst.read_bytes()
command = b"    /usr/bin/cscli hub upgrade\n"
if original.count(command) != 1:
    raise SystemExit("Unexpected postinst: inspect this package version before continuing")

backup_dir = Path("/var/backups") / datetime.now().strftime("crowdsec-postinst-%Y%m%d-%H%M%S")
backup_dir.mkdir(mode=0o700)
shutil.copy2(postinst, backup_dir / "crowdsec.postinst")
try:
    postinst.write_bytes(original.replace(
        command, b'    echo "Hub data refresh deferred: CDN unavailable"\n'
    ))
    subprocess.run(["dpkg", "--configure", "crowdsec"], check=True)
finally:
    postinst.write_bytes(original)
PY
sudo dpkg --audit
dpkg-query -s crowdsec crowdsec-firewall-bouncer-nftables | sed -n '/^Package:/p; /^Status:/p; /^Version:/p'
```

У обоих пакетов ожидается `Status: install ok installed`. В исходном `postinst` снова должна присутствовать команда `hub upgrade`. На проверенном сервере LAPI уже слушал 8080, поэтому сообщение установщика о занятом порте проверялось через состояние `crowdsec.service` и локальные API; оно не означало, что Engine остановлен.

Этот приём завершает настройку пакета с имеющимися данными и не восстанавливает доступ к CDN. При следующем обновлении пакета или запуске `crowdsec-hubupdate.service` сетевой сбой может повториться. После восстановления сети выполните обычные обновления из раздела 2, затем `sudo crowdsec -t` и reload/restart CrowdSec. До этого автоматические обновления всех правил и данных не считаются подтверждёнными.

## 10. Что подтверждено на сервере

На `192.168.1.100` и сайте `https://px.qu3.ru` проверены: рабочие службы CrowdSec/Angie/firewall bouncer; чтение SSH-журнала; потребление firewall bouncer потока решений LAPI; ключ APM; разбор combined-журнала; обнаружение тестового пути; GET `/` с кодом `200` и HEAD `/.env` с кодом `403` через локальный Angie и с клиентской машины. Счётчик in-band правила увеличился, TLS проверялся штатно. Итоговый профиль использует `observe=false`.

Реальный SSH-brute-force/IP-ban, CAPTCHA, большие тела, streaming, HTTP/3 и поведение при отказах этим прогоном не проверялись. Другие сайты требуют подключения профиля и своей проверки. Подробности приёмки: [VALIDATION.md](VALIDATION.md), оставшаяся матрица: [COMPATIBILITY.md](COMPATIBILITY.md).

## Источники

- [Общая настройка AppSec](https://docs.crowdsec.net/docs/appsec/quickstart/general_setup/).
- [Firewall bouncer и локальные переопределения](https://docs.crowdsec.net/u/bouncers/firewall/).
- [Конфигурация CrowdSec и `.yaml.local`](https://docs.crowdsec.net/docs/configuration/crowdsec_configuration/).
- [Сетевые обращения CrowdSec](https://docs.crowdsec.net/docs/configuration/network_management/).
- [Источник journald](https://docs.crowdsec.net/docs/log_processor/data_sources/journald/).
- [Выбор ветки Hub в CrowdSec 1.8.2](https://github.com/crowdsecurity/crowdsec/blob/v1.8.2/cmd/crowdsec-cli/core/require/branch.go).
- [Правила `appsec-default`](https://github.com/crowdsecurity/hub/blob/master/appsec-configs/crowdsecurity/appsec-default.yaml).
- [Блокирующее правило `vpatch-env-access`](https://github.com/crowdsecurity/hub/blob/master/appsec-rules/crowdsecurity/vpatch-env-access.yaml).
