# راهنمای تحویل و مالکیت CYPHER

این سند وضعیت واقعی نسخهٔ فعلی و اقلامی را که مالک باید نگهداری کند، ثبت می‌کند. این پروژه هنوز MVP است و تا زمانی که API و worker روی میزبان دائمی مستقر نشده‌اند، سرویس ۲۴/۷ محسوب نمی‌شود.

## مخزن و نسخه‌ها

- مخزن: https://github.com/nemesis199555-beep/cypher-2
- شاخهٔ اصلی: `main`
- آخرین تغییرات هسته در زمان نگارش: قابلیت پشتیبان‌گیری و بازیابی رمزگذاری‌شده SQLite.
- آزمون CI آخرین ماژول backup: 194 passed.
- APK آزمایشی Android: از GitHub Actions، workflow run شمارهٔ 51809507931، artifact با نام `cypher-android-debug-apk`.
- Artifact فعلی 14 روز پس از ساخت منقضی می‌شود؛ پس از دریافت، فایل APK را در دو محل امن نگه دارید.

## دریافت و نصب APK آزمایشی

1. وارد https://github.com/nemesis199555-beep/cypher-2/actions/runs/51809507931 شوید.
2. در بخش Artifacts، فایل `cypher-android-debug-apk` را دانلود و ZIP را باز کنید.
3. فایل `app-debug.apk` را روی Android نصب کنید. ممکن است Android اجازهٔ نصب از منبع مورد استفاده را بخواهد.
4. این APK نسخهٔ Debug برای آزمایش است؛ نسخهٔ Release امضاشده و انتشارپذیر هنوز ساخته نشده است.
5. در صفحهٔ ورود، نشانی HTTPS سرور API را در فیلد «نشانی سرور سایفر» وارد و ذخیره کنید. تا قبل از استقرار backend، ورود/ثبت‌نام و قابلیت‌های متصل کار نمی‌کنند.

## چیزهایی که مالک باید امن نگه دارد

این مقادیر را در Secret Manager میزبان یا password manager نگه دارید؛ هرگز در GitHub، اسکرین‌شات عمومی یا چت قرار ندهید.

- `JWT_SECRET`: مقدار تصادفی و یکتای حداقل 32 کاراکتری؛ برای امضا و اعتبارسنجی access tokenها.
- `CYPHER_MEMORY_KEY`: کلید تصادفی 32 بایتی با قالب URL-safe Base64؛ برای رمزگشایی حافظه‌ها، گفتگوها و فایل‌های backup رمزگذاری‌شده. گم‌شدن آن می‌تواند داده‌های رمزگذاری‌شده را غیرقابل‌بازیابی کند.
- کلیدهای API مدل‌ها، در صورت استفاده: مثلاً `OPENAI_API_KEY`، `ANTHROPIC_API_KEY`، `GOOGLE_AI_API_KEY` و نام‌های سفارشی که در `*_API_KEY_ENV` تنظیم می‌شوند.
- `TAVILY_API_KEY` فقط اگر جست‌وجوی وب و ابزارهای Evolution موردنیاز باشد.
- فایل‌های backup با پسوند `.cypherbackup`؛ حداقل یک کپی خارج از میزبان اصلی نگه دارید.

فایل `.env.example` فقط نمونه و placeholder دارد و کلید واقعی نیست. از آن یک `.env` خصوصی بسازید و آن را commit نکنید.

## ساخت کلیدها

برای ساخت `JWT_SECRET` از مولد امن سیستم‌عامل یا password manager استفاده کنید. برای ساخت `CYPHER_MEMORY_KEY` در محیطی که Python دارد:

```bash
python -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

خروجی را مستقیماً در Secret Manager یا فایل `.env` خصوصی قرار دهید. کلید را در این سند ننویسید.

## راه‌اندازی backend و worker

نیازمندی: میزبان همیشه‌روشن با Python 3.11+، فضای ذخیره‌سازی پایدار، HTTPS، و امکان اجرای دو process (API و worker). API و worker باید از همان دیتابیس و همان کلیدهای محیطی استفاده کنند.

```bash
git clone https://github.com/nemesis199555-beep/cypher-2.git
cd cypher-2
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

در `.env` خصوصی دست‌کم این موارد را تنظیم کنید:

```dotenv
JWT_SECRET=<random-secret-at-least-32-characters>
CYPHER_MEMORY_KEY=<generated-url-safe-base64-32-byte-key>
DATABASE_PATH=./data/cypher.db
CYPHER_ALLOWED_ORIGINS=https://localhost
CYPHER_AGENT_CAPABILITIES=memory.read
```

سپس API و worker را در دو process جدا اجرا کنید:

```bash
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
python -m backend.app.worker_main
```

در تولید، reverse proxy و دامنهٔ HTTPS، process supervision، firewall و storage پایدار لازم است. پورت API را بدون TLS و کنترل دسترسی مستقیماً روی اینترنت منتشر نکنید. برای Docker از `docker-compose.yml` استفاده کنید؛ API و worker volume مشترک و `.env` مشترک دارند.

پس از استقرار، `https://YOUR-DOMAIN/health` باید پاسخ سلامت بدهد. سپس همان دامنه را در APK وارد کنید و از داخل برنامه حساب بسازید.

## اتصال مدل هوش مصنوعی

تا وقتی حداقل یک provider معتبر با model ID معتبر و API key تنظیم نشود، CYPHER مدل بیرونی فعالی ندارد. در `.env`، provider را مطابق `.env.example` پیکربندی کنید؛ برای نمونه نام provider، protocol، base URL، model name، priority و متغیر محیطی کلید API. کلید واقعی فقط در Secret Manager قرار گیرد.

برای جست‌وجوی وب، `TAVILY_API_KEY` را اضافه و capabilityهای لازم را آگاهانه فعال کنید. پیش‌فرض عامل فقط `memory.read` است. قابلیت‌های نوشتن حافظه، جست‌وجوی وب و تحقیق تکاملی را فقط وقتی لازم دارید اعطا کنید.

## پشتیبان‌گیری و بازیابی

ساخت و بررسی backup:

```bash
python -m backend.app.backup create --output ./backups/cypher-backup.cypherbackup
python -m backend.app.backup verify --input ./backups/cypher-backup.cypherbackup
```

بازیابی به مسیر دیتابیس جدید:

```bash
python -m backend.app.backup restore --input ./backups/cypher-backup.cypherbackup --database ./recovered/cypher.db
```

برای جایگزینی دیتابیس موجود، ابتدا API و worker را متوقف و سپس طبق README از `--force` استفاده کنید. backup حاوی secrets و API keyها نیست. بازیابی داده‌های رمزگذاری‌شده به همان `CYPHER_MEMORY_KEY` نیاز دارد.

## وضعیت قابلیت‌ها و محدودیت‌ها

پیاده‌سازی شده: حساب و ورود، حافظهٔ رمزگذاری‌شده، چت چندمدلی با fallback، عامل برنامه‌ریز و ابزارهای مجازشده، مأموریت‌های پس‌زمینه و تکرارشونده، worker، journal یادگیری و ارزیابی، Evolution research/proposals با بررسی مالک، PWA، پوستهٔ Android، و backup/verify/restore رمزگذاری‌شده.

هنوز لازم است: استقرار دائمی و واقعی API+worker، دامنه و TLS، تنظیم provider و مدل واقعی، APK Release امضاشده، مدیریت امن کلید امضای Android، محدودسازی نرخ API، بازیابی حساب، چرخش کلید، زمان‌بندی خودکار backup خارج از میزبان، و تست/مانیتورینگ عملیاتی.

این پروژه در وضعیت فعلی «MVP قابل‌آزمایش» است؛ نه یک دستیار خودمختارِ کاملاً عملیاتی و ۲۴/۷. هیچ یادگیری آنلاین به معنی آموزش خودکار وزن‌های مدل نیست؛ Evolution فعلی تحقیق محدود و پیشنهادهای نیازمند بازبینی مالک است و خودکار کد را تغییر یا deploy نمی‌کند.
