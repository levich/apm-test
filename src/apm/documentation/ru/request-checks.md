# Порядок проверок запроса

Порядок определяется фазами Angie, а не порядком полей в форме или строк директив. Ниже описан обычный запрос к прокси-хосту APM со стандартным `satisfy all` и закреплённой сборкой Angie 1.12.4. Выключенные проверки пропускаются. Произвольные директивы администратора и глобальные настройки existing-Angie могут менять обработку.

| Этап | Проверки и результат |
| --- | --- |
| 1. TLS / mTLS | На HTTPS Angie запрашивает сертификат согласно профилю клиентского CA. Проверяет доверенную цепочку, сроки, глубину и загруженный CRL. Ошибочный сертификат или отсутствие обязательного сертификата останавливают запрос до внешней авторизации. На HTTP клиентского TLS-сертификата нет. |
| 2. Ранние HTTP-проверки | Серверный фильтр User-Agent, выбор самого длинного подходящего префикса location и проверка размера тела. В обычном location географический запрет возвращает 403, затем при необходимости HTTP перенаправляется на HTTPS с 308. |
| 3. Лимиты | Настроенные ограничения частоты запросов и числа соединений выполняются до фазы доступа. |
| 4. IP ACL | Списки объединяются в выбранном порядке; первое совпавшее правило определяет IP-решение. Если правила есть, но записи all нет, APM дописывает deny all. Пустые IP-правила не ограничивают адрес. |
| 5. Basic Auth | Проверка пользователей и паролей, если они настроены в действующих списках доступа. |
| 6. Внешняя авторизация | Внутренний auth_request проверяет сессию у провайдера. 2xx разрешает продолжение, 401 вызывает 302 на вход при включённом redirect_login, 403 запрещает доступ. Другой статус или недоступный сервис приводит к ошибке, а не разрешению. При входе по сертификату здесь возможен локальный ответ 204 без обращения к сервису. |
| 7. CrowdSec / AppSec | Lua-обработчик в конце фазы доступа проверяет IP-решения и при необходимости содержимое запроса. Учитываются observe, CAPTCHA и настроенный режим отказа интеграции. |
| 8. Backend | Только после прохождения проверок запрос проксируется приложению. Известные identity-заголовки берутся из разрешённых ответов авторизации; заголовки X-SSL-Client-* к приложению не передаются. |

## Схема входа по сертификату или через внешний сервис

Схема отображается в офлайн-руководстве без JavaScript. Для этого сценария включите `client_certificate_bypass` в [профиле авторизации](auth-providers.md), задайте клиентскому CA `verify=optional`, включите HTTPS и HTTP → HTTPS у хоста. Действующее значение `satisfy`, взятое из первого ACL, должно быть `all`. Без ACL APM задаёт `satisfy all` явно, в том числе в existing-Angie.

```text
HTTPS → проверка клиентского сертификата
  ├─ недействительный → отказ
  └─ действительный или отсутствует
       ↓ User-Agent → location → GeoIP → лимиты → IP ACL → Basic Auth
       ↓ auth_request
       ├─ сертификат проверен (SUCCESS) → локальный 204
       └─ сертификата нет → внешний сервис
                            ├─ 2xx → продолжение
                            ├─ 401 → внешний вход (302) либо 401
                            └─ 403 / ошибка → отказ / ошибка
       ↓ CrowdSec / AppSec
       ↓ приложение
```

Сертификат заменяет только внешний вход. Он не отменяет IP, Basic Auth, GeoIP, лимиты и CrowdSec/AppSec. Само наличие PEM или HTTP-заголовка недостаточно: нужен `SUCCESS` проверки выбранным CA. Заголовки пользователя и cookie внешней сессии при локальном разрешении не создаются. Если приложение требует идентичность от провайдера, оставьте обход выключенным и включите передачу сертификата в сервис авторизации.

## Сочетание и наследование

- `satisfy all` требует прохождения всех настроенных обработчиков доступа. `satisfy any` после разрешения по IP, Basic Auth или auth_request может пропустить последующие обработчики, включая CrowdSec. Обязательный mTLS, ранние запреты и лимиты к этой альтернативе не относятся. APM отклоняет сочетание входа по сертификату и действующего `satisfy any`.
- При нескольких ACL `satisfy` и `pass_auth` берутся из первого списка. Location `inherit` использует собственные списки, если выбраны, иначе списки хоста; `replace` требует своих списков; `public` убирает только IP ACL и Basic Auth.
- Путь без собственного профиля внешней авторизации наследует профиль хоста. Обе новые опции относятся к профилю и действуют на все использующие его хосты и пути. mTLS задаётся для всего HTTPS-хоста и действует также на его служебные пути.
- ACME `/.well-known/acme-challenge/` и Authentik `/outpost.goauthentik.io/` имеют отдельные locations без обычных IP ACL, Basic Auth, auth_request, GeoIP-отказа и CrowdSec. Серверный фильтр User-Agent и HTTPS mTLS сохраняются. HTTP ACME остаётся доступен без mTLS. Authentik start/callback не должен требовать собственной внешней авторизации.
- Пока серверный сертификат хоста не готов, обычный путь возвращает 503; доступ к backend не открывается.

## Документация Angie

- [SSL: ssl_verify_client, CRL, ошибки и переменные сертификата](https://angie.software/angie/docs/configuration/modules/http/http_ssl/).
- [HTTP: satisfy и выбор location](https://angie.software/angie/docs/configuration/modules/http/).
- [Access: порядок allow/deny](https://angie.software/angie/docs/configuration/modules/http/http_access/), [Basic Auth](https://angie.software/angie/docs/configuration/modules/http/http_auth_basic/), [Auth Request: статусы подзапроса](https://angie.software/angie/docs/configuration/modules/http/http_auth_request/).
- [Rewrite: if и return до проверки доступа](https://angie.software/angie/docs/configuration/modules/http/http_rewrite/).
- [Limit Req](https://angie.software/angie/docs/configuration/modules/http/http_limit_req/), [Limit Conn](https://angie.software/angie/docs/configuration/modules/http/http_limit_conn/), [Proxy: proxy_set_header](https://angie.software/angie/docs/configuration/modules/http/http_proxy/).
- [Lua в Angie](https://angie.software/angie/docs/configuration/modules/external-modules/lua/) и [access_by_lua_file: конец фазы доступа](https://github.com/openresty/lua-nginx-module/tree/v0.10.29#access_by_lua_file).

[Внешняя авторизация](auth-providers.md) · [Клиентские CA](client-cas.md) · [Диагностика IP](diagnostics.md) · [Оглавление](index.md)
