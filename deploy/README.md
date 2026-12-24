# Запуск на сервере

## Какой сервер арендовать

VPS с **Ubuntu 24.04**, 1 ядро, 1 ГБ памяти, диск от 20 ГБ. Из страны сервера должны быть доступны Telegram и Claude API. Для ботов домен не нужен, для сайта понадобится.

## Установка

1. Подключитесь к серверу. Адрес и пароль пришлёт хостинг.

```bash
ssh root@АДРЕС_СЕРВЕРА
```

2. Скачайте проект:

```bash
git clone https://github.com/sahibkamalov02-hash/studbaza /opt/studbaza
```

Если репозиторий закрытый, сначала выполните раздел «Закрытый репозиторий».

3. Установите:

```bash
bash /opt/studbaza/deploy/install.sh
```

4. Впишите токены и реквизиты. Сохранить: Ctrl+O, Enter. Выйти: Ctrl+X.

```bash
nano /opt/studbaza/.env
```

5. Повторите команду из шага 3. Рабочий бот запустится. Отправьте ему `/id` в личном чате, в чате управления и в канале команды.
6. Впишите номера в `.env` (шаг 4) и ещё раз повторите шаг 3. Готово: боты сами запускаются после сбоя и перезагрузки сервера.

**Не запускайте тех же ботов одновременно на компьютере и на сервере**: Telegram отдаёт сообщения только одному из них.

## Сайт

1. Купите домен и в его настройках DNS создайте запись типа A с адресом сервера. Она начинает работать в срок от нескольких минут до суток.
2. Впишите в `/opt/studbaza/.env` имя клиентского бота `CLIENT_BOT_USERNAME` и домен `SITE_DOMAIN`.
3. Повторите установку. Она поставит веб-сервер Caddy, он сам получит сертификат HTTPS:

```bash
bash /opt/studbaza/deploy/install.sh
```

Если у хостинга включён сетевой экран, откройте в нём порты 80 и 443.

## Каждый день

Работают ли боты:

```bash
systemctl status studbaza-staff studbaza-client studbaza-web --no-pager
```

Последние записи и ошибки:

```bash
journalctl -u studbaza-staff -u studbaza-client -u studbaza-web -n 50 --no-pager
```

После любой правки `.env` повторите шаг 3. Обновить до новой версии с GitHub:

```bash
bash /opt/studbaza/deploy/update.sh
```

## Копии базы

Каждую ночь в 03:17 по Ташкенту база и файлы сохраняются в `/var/backups/studbaza`, хранятся 7 последних копий. Сделать копию сейчас:

```bash
systemctl start studbaza-backup && ls -lh /var/backups/studbaza
```

**Эти копии лежат на том же сервере и пропадут вместе с ним.** Раз в неделю скачивайте их. Команда выполняется на вашем компьютере:

```bash
scp -r root@АДРЕС_СЕРВЕРА:/var/backups/studbaza ./studbaza-backups
```

В архивах данные клиентов и чеки, никому их не передавайте. Файл `.env` в копию не входит: храните токены отдельно, в менеджере паролей.

### Восстановление

Остановите ботов и сайт:

```bash
systemctl stop studbaza-staff studbaza-client studbaza-web
```

Отложите текущие данные и распакуйте копию, подставив её имя:

```bash
mv /var/lib/studbaza /var/lib/studbaza.old && install -d -o studbaza -g studbaza -m 750 /var/lib/studbaza && tar -xzf /var/backups/studbaza/ИМЯ_КОПИИ.tar.gz -C /var/lib/studbaza && chown -R studbaza:studbaza /var/lib/studbaza
```

Запустите их снова:

```bash
systemctl start studbaza-staff studbaza-client studbaza-web
```

## Закрытый репозиторий

Создайте на сервере ключ только для чтения этого проекта:

```bash
ssh-keygen -t ed25519 -N "" -f /root/.ssh/id_ed25519 && cat /root/.ssh/id_ed25519.pub
```

Скопируйте выведенную строку в GitHub: репозиторий → Settings → Deploy keys → Add deploy key. Галочку «Allow write access» не ставьте.

Если проект ещё не скачан:

```bash
git clone git@github.com:sahibkamalov02-hash/studbaza.git /opt/studbaza
```

Если уже скачан:

```bash
git -C /opt/studbaza remote set-url origin git@github.com:sahibkamalov02-hash/studbaza.git
```
