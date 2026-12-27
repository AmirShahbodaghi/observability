# راه‌اندازی کنار Exporter فعلی

نیازمندی‌ها: Docker Compose v2 روی لینوکس، دسترسی به تصویر python:3.13-slim و توکن GitLab با read_api و دسترسی خواندن جاب‌های پروژه‌ها. سرویس فعلی و JSON داشبورد Live تغییر نمی‌کنند.

## ۱. نصب

```bash
cd gitlab-job-exporter
bash setup.sh
docker compose up -d --force-recreate
docker compose logs --tail=30
```

- GitLab URL آدرس پایه HTTPS بدون api/v4 است. برای CA خصوصی، فایل زنجیره CA را با نام internal-ca.pem کنار compose.yaml بگذارید و دو خط کامنت مربوط به CA را در آن فعال کنید.
- PROM_URL آدرس خود Prometheus بدون api/v1 است، نه پورت 8080 اکسپورتر قبلی. این نسخه دسترسی مستقیم بدون احراز هویت به API خواندن Prometheus را فرض می‌کند. درون کانتینر localhost به همان کانتینر اشاره دارد.
- LISTEN_IP آدرس میزبان Docker است. اگر Prometheus روی سیستم‌عامل همان میزبان اجرا می‌شود، پیش‌فرض 127.0.0.1 کافی است؛ خود Prometheus باید از شبکه کانتینر قابل دسترسی باشد. برای سرور جداگانه IP خصوصی میزبان Docker را وارد کنید و دسترسی 9785 را فقط به Prometheus بدهید. روی اینترنت منتشر نکنید.
- اگر Prometheus در داکر روی همان میزبان است، ترجیحاً سرویس را به شبکه اختصاصی موجود آن وصل کنید. نام شبکه را با دستور زیر پیدا کنید (نام کانتینر را جایگزین کنید):

```bash
docker inspect prometheus --format '{{json .NetworkSettings.Networks}}'
```

برای شبکه اختصاصی Compose (نه bridge پیش‌فرض)، فایل compose.override.yaml کنار compose.yaml بسازید و نام شبکه را جایگزین کنید:

```yaml
networks:
  default:
    external: true
    name: monitoring_default
```

در این حالت هنگام setup.sh، آدرس نمونه Prometheus برابر http://prometheus:9090 است (نام سرویس واقعی را بگذارید). LISTEN_IP را پیش‌فرض بگذارید و برای scrape از gitlab-job-details:9785 استفاده کنید. پس از تغییر تنظیمات دستور docker compose up -d --force-recreate را دوباره اجرا کنید.

## ۲. تنظیم Prometheus

زیر لیست موجود scrape_configs این مورد را اضافه کنید. آدرس را با توجه به بخش بالا عوض کنید:

```yaml
  - job_name: gitlab-tag-job-details
    scrape_interval: 30s
    static_configs:
      - targets: ['gitlab-job-details:9785']
```

پیکربندی را با promtool check config بررسی و Prometheus را reload کنید. برای بررسی از داخل کانتینر اکسپورتر:

```bash
docker compose exec gitlab-job-details python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9785/metrics').read().decode()[:2000])"
```

در Prometheus کوئری‌های زیر را جداگانه اجرا کنید:

```promql
up{job="gitlab-tag-job-details"}
ci_job_collector_ok
ci_job_collector_pipelines
ci_job_collector_jobs
ci_failed_job_pipeline_id
```

up=0 یعنی مشکل scrape. اگر collector_ok صفر شد لاگ را بررسی کنید (401/403 دسترسی، 404 مسیر پروژه یا مجوز، خطای TLS گواهی). اگر pipelines صفر است وضعیت تگ‌ها، job="gitlab-pipeline" و بازه زمانی را بررسی کنید. collector_ok=1 فقط یعنی درخواست‌ها موفق بودند. در نبود پایپلاین ناموفق، توکن هنوز آزمایش نشده است. مقدار متریک آخر شناسه Pipeline است و سه لیبل b_failed_job، c_stage و d_reason نام جاب، مرحله و دلیل خطا را به داشبورد قبلی می‌دهند.

فقط آخرین پایپلاین ثبت‌شده هر پروژه و تگ که ناموفق و در بازه LOOKBACK_SECONDS (پیش‌فرض ۲۴ ساعت) است بررسی می‌شود. هر ۳۰ ثانیه بعد از پایان چرخه به Prometheus مراجعه می‌شود؛ کش GitLab دو دقیقه است. جاب‌های allow_failure، تلاش‌های قبلی و فرزندان جداگانه خوانده نمی‌شوند. شکست بدون جاب متناظر یا نبود failure_reason می‌تواند خط تیره ایجاد کند. داشبورد قبلی را دوباره وارد نکنید. فایل gitlab_token محرمانه است؛ آن را منتشر نکنید.
