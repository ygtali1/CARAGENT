# CARAGENT — Toyota GraphRAG

> Projenin amacı, mimarisi, veri hattı, Neo4j modeli ve çalıştırma adımlarını tek yerde görmek
> için [CARAGENT proje rehberine](docs/project-guide.md) bakın.

Toyota kılavuzlarını okuyup Neo4j graph veritabanını otomatik oluşturur. Model ve yıl seçilerek sorulan sorular için ilgili kılavuz metnini, kaynak bağlantısını ve sayfayı gösterir. Yerel Ollama modeli açıldığında Türkçe yanıt üretir.

Başlangıç verisi **Lemon Manuals / Toyota Corolla LE / 2024 / Repair and Diagnosis** sayfalarıdır. İçe aktarma bütün Toyota modellerine açık, bu ilk veri seti sınırlıdır. Rust kullanılmaz: proje Python 3.12 + Neo4j + RAG/GraphRAG üzerine kuruludur.

## Hızlı başlangıç — Windows / PyCharm

1. Docker Desktop'ı açın. Lemon'dan indirilen Corolla LE 2024 `.zip` dosyasını `data/2024 Toyota Corolla LE/` klasörüne çıkarın (`index.html` ve `pages/` bu klasörde olmalı). Bu klasör repoya eklenmez.
2. PyCharm → Settings → Project → Python Interpreter alanında proje ortamını seçin: `C:\dev\CARAGENT\.venv\Scripts\python.exe`. Python sürümü 3.12 olmalı. `environment.yml` veya kurulum `.exe` dosyası interpreter değildir.
3. Proje terminalinde aşağıdaki komutları çalıştırın:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py setup
.\.venv\Scripts\python.exe main.py enable-llm
.\.venv\Scripts\python.exe main.py serve
```

Sohbet ekranı: **http://127.0.0.1:8000**. Mesajlar alt alta korunur; takip soruları önceki konuşma ile birlikte işlenir. Kaynak bağlantıları ve kayıtlı metinler her cevabın altında açılır. Sohbet bu tarayıcıda saklanır; "Yeni sohbet" veya araç değişikliği konuşmayı sıfırlar. PyCharm'da `main.py` dosyasını parametresiz çalıştırmak da ekran sunucusunu başlatır. Çalışma dizini `C:\dev\CARAGENT`, interpreter `.venv\Scripts\python.exe` olmalı.

Arayüz Neo4j ve Ollama durumunu ayrı rozetlerle gösterir. Her yanıtta sorgunun niyeti,
CAR-6 kategorisi, ilgili araç sistemi, P0–P2 önceliği, seçilen kaynak ve graph fact sayısı
görülebilir. Retrieval sırası full-text/semantic kategori araması, typed entity eşleşmesi,
ilişki kanıtı ve kaynak deduplikasyonudur. Ollama yalnız bu güncel kanıt paketinden Türkçe yanıt
üretir; geçersiz veya kaynaksız citation kabul edilmez.

`setup` klasördeki tüm makaleleri (~34 bin) Neo4j'ye yazar ve uzun sürer; hızlı deneme için `setup --limit 12` ilk 12 makaleyle yetinir.

Alternatif kurulum: `powershell -ExecutionPolicy Bypass -File scripts/setup.ps1 -Limit 12` (`-Limit` verilmezse tüm klasör). Bu betik mevcut venv'i kullanır; venv oluşturmaz.

Bağımlılık listesi proje kökündeki `requirements.txt` içindedir; paketler `.venv\Lib\site-packages` içine kurulur. Conda gerekli değildir.

Bu bilgisayarda test edilen paket sürümlerini birebir kurmak için `pip install -r requirements-lock.txt` kullanabilirsiniz. Bu kilit dosyası test paketlerini de içerir.

## Türkçe yanıt üreten yerel model

Sohbet için yerel model gerekir. Kurulumda henüz çalıştırmadıysanız modeli kurup etkinleştirin:

```powershell
.\.venv\Scripts\python.exe main.py enable-llm
.\.venv\Scripts\python.exe main.py serve
```

Bu komut projeye ait Ollama konteynerini başlatır, `qwen2.5:3b` modelini indirir ve `.env` içinde `ANSWER_MODE=ollama` ayarlar. İlk indirme Docker imajıyla birlikte birkaç GB'tır; model tek başına yaklaşık 1.9 GB'tır. Başka model: `main.py enable-llm --model <ollama-modeli>`. Uygulama açıksa durdurup yeniden başlatın. API anahtarı gerekmez. Model hazır değilse sohbet içinde durum açıklanır; kaynaklar ayrıca açılabilir.

## Neo4j graph'ını görmek

**http://127.0.0.1:7474** adresini açın. Kullanıcı `neo4j`, parola yerel `.env` dosyasında `NEO4J_PASSWORD` değeridir. Bağlantı `bolt://127.0.0.1:7687`.

```cypher
MATCH p=(v:CaragentVehicle)-[:HAS_MANUAL]->(:CaragentManual)
        -[:HAS_PAGE]->(:CaragentPage)-[:HAS_CHUNK]->(:CaragentChunk)
RETURN p LIMIT 50;
```

Parça adı bağlantıları:

```cypher
MATCH p=(c:CaragentChunk)-[:MENTIONS]->(t:CaragentTopic)
RETURN p LIMIT 50;
```

Kaynak kanıtına bağlı domain grafı:

```cypher
MATCH p=(c:CaragentChunk)-[:SUPPORTS]->(e:CaragentEntity)
          -[:APPLIES_TO|HAS_VALUE|HAS_INTERVAL|WARNS_ABOUT|PART_OF|
             REQUIRES|INDICATES|RESOLVED_BY|AFFECTS]->(:CaragentEntity)
RETURN p LIMIT 50;
```

## Başka Toyota kılavuzları eklemek

Veri yalnızca indirilmiş Lemon klasöründen okunur; ağ ve Neo4j gerekmez. Klasör çıkarılmış olmalı (`index.html` ve `pages/` içermeli). Klasör verilmezse `data/2024 Toyota Corolla LE` kullanılır:

```powershell
.\.venv\Scripts\python.exe main.py ingest-local "data/2024 Toyota Corolla LE"
.\.venv\Scripts\python.exe main.py chunk data/processed/toyota-corolla-le-2024-local-brakes.json --output data/processed/toyota-corolla-le-2024-local-brakes-chunks.json
```

`ingest-local` tek bir büyük manifest yerine kategoriye göre bölünmüş birkaç dosya yazar: `...-local-brakes.json` (fren ile ilgili her makale, kategorisi ne olursa olsun), `...-local-powertrain.json`, `...-local-chassis-body.json`, `...-local-electrical-comfort.json`, `...-local-general.json` ve eşleşmeyen kategoriler için `...-local-other.json`. Her dosya kendi başına geçerli bir `schema_version=1` manifestidir; `chunk`/`extract`/`ingest` komutlarına ayrı ayrı verilebilir. Sayıları (makale, elenen sayfa, hata, hangi makale hangi dosyaya gitti) `...-local-report.json` dosyasına, `manifests` ve `groups` alanlarında yazar. Lemon her makaleyi iki kez içerir; `Repair and Diagnosis (Single Page)` kopyası atlanır. Farklı varyant/trim uyarısı taşıyan sayfalar (ör. Corolla Hybrid işçilik süreleri) varsayılan olarak alınmaz; `--include-other-variants` ile eklenebilir. `--workers` paralel süreç sayısını, `--limit N` deneme için ilk N makaleyi belirler.

Her makale için sayfanın breadcrumb'ından orijinal Lemon URL'si hesaplanır (internete bağlanılmaz). Bu URL Neo4j'deki kılavuz kimliği ve sohbet ekranındaki kaynak bağlantısı olarak kullanılır.

**URL'den tarama devre dışı.** Siteyi internetten tarayan eski kod `caragent/crawl_url.py` içinde korunur ve testleri çalışmaya devam eder, ancak CLI'dan çağrılmaz (`crawl` komutu kaldırıldı).

Chunklama varsayılan olarak 1000 karakter ve 150 karakter overlap kullanır. Karakter yöntemi başlık, paragraf, cümle ve işlem adımı sınırlarını mümkün olduğunda korur. Boşlukla ayrılmış token veya paragraf tabanlı çalışma da seçilebilir:

```powershell
.\.venv\Scripts\python.exe main.py ingest data/processed/corolla-2024.json --chunk-strategy token --chunk-size 250 --chunk-overlap 40
.\.venv\Scripts\python.exe main.py ingest data/processed/corolla-2024.json --chunk-strategy paragraph --chunk-size 5 --chunk-overlap 1
```

Üç varsayılan profili Neo4j gerektirmeden karşılaştırmak için:

```powershell
.\.venv\Scripts\python.exe main.py benchmark-chunks data/examples/manifest.json --queries data/examples/benchmark-queries.json
```

Ölçüm yöntemi ve önerilen değerler [CAR-5 parametre raporunda](docs/ingest-parameter-report.md) açıklanır. Her chunk kılavuz, sayfa, kaynak URL, sıra ve araç metadata'sını taşır. Yapısal davranış ve boyut karşılaştırmaları için [chunklama dokümanına](docs/chunking.md) bakın.

2024 Corolla LE sahiplerinin tekrar eden soru tipleri, 44 bağımsız soru, 12 takip sorusu ve
P0–P2 önceliklendirmesiyle [CAR-6 kullanıcı sorusu araştırmasında](docs/user-question-research.md)
yer alır. Makinece okunabilir soru seti `data/examples/corolla-2024-user-questions.json`
dosyasındadır. Bu sınıflandırma chunk metadata'sını ve domain graph modelini yönlendirir;
araştırma sonuçları tek başına teknik doğruluk veya arıza teşhisi sayılmaz.

Chunk'lardan kaynakla doğrulanmış entity ve relationship JSON'u üretmek için:

```powershell
.\.venv\Scripts\python.exe main.py extract data/processed/toyota-corolla-le-2024.json --mode rules
```

Kurallı ve Ollama tabanlı extraction, JSON şeması, normalizasyon ve kalite ölçümü [entity extraction dokümanında](docs/entity-extraction.md) açıklanır. Bu aşama Neo4j'ye domain node'u yazmaz.

Extraction çıktısını kaynak kanıtlarıyla birlikte Neo4j'ye idempotent olarak aktarmak için:

```powershell
.\.venv\Scripts\python.exe main.py ingest-extraction data/processed/entity-extraction.json
```

Mevcut CARAGENT verisini temizleyip manifest, chunk ve extraction çıktısından yeni şemayı
tek akışta yeniden kurmak için:

```powershell
.\.venv\Scripts\python.exe main.py rebuild-graph `
  data/processed/toyota-corolla-le-2024.json `
  data/processed/entity-extraction.json
```

Komut silmeden önce extraction şemasını ve bütün kanıt chunk'larını manifest üzerinde doğrular.
Yalnız `Caragent*` etiketli node'lar silinir; Neo4j'deki başka veriler hedeflenmez.

Transaction, kaynak doğrulama, bağlantı havuzu ve filtreli sorgulama ayrıntıları [graph yönetimi dokümanında](docs/graph.md) açıklanır.

Yerel PDF, TXT, MD veya HTML dosyaları için dosyanın yanına manifest koyun:

```json
{
  "schema_version": 1,
  "manuals": [{
    "key": "toyota-corolla-2024-owner-us",
    "title": "Toyota Corolla 2024 Owner Manual",
    "vehicle": {"make": "Toyota", "model": "Corolla", "year": 2024, "market": "US/Canada"},
    "language": "en",
    "source": "https://www.toyota.com/owners/",
    "file": "corolla-2024.pdf"
  }]
}
```

Yukarıdaki dosya adı örnektir; gerçek PDF'yi siz sağlamalısınız. `file` yolu manifestin konumuna göredir. Sonra `main.py ingest <manifest-yolu>` çalıştırın. Metin içermeyen taranmış PDF için önce OCR gerekir. `data/examples/manifest.json` yalnız yazılım testinde kullanılan sentetik veridir; gerçek araç talimatı içermez, başlangıç kurulumunda yüklenmez.

## Komutlar ve API

```powershell
.\.venv\Scripts\python.exe main.py --help
.\.venv\Scripts\python.exe main.py stats
.\.venv\Scripts\python.exe main.py vehicles
.\.venv\Scripts\python.exe main.py ask "motor yağı seviyesi" --vehicle <vehicles-komutundaki-id>
```

API dokümanı: http://127.0.0.1:8000/docs

| Endpoint | İşlev |
|---|---|
| `GET /api/health` | Neo4j, Ollama ve seçili modelin hazır olma durumu |
| `GET /api/vehicles` | İçe aktarılmış araçlar |
| `GET /api/stats` | Graph kayıt sayıları |
| `GET /api/graph/{vehicle_id}` | Araç, belge ve parça bağlantıları |
| `POST /api/ask` | `question`, `vehicle_id`, isteğe bağlı `limit` ve `history` ile sohbet cevabı |

`history`, geçmiş user/assistant mesaj çiftlerini içerir; en fazla 12 mesaj gönderilir. Sistem
talimatları istemciden kabul edilmez. Sunucu yakın konuşma turlarını sınırlı bir bağlam bütçesiyle
modele aktarır. "Peki bunu…" gibi takip sorularında önceki kullanıcı konusu aramaya eklenir;
açıkça belirtilen yeni bir parça konusu ayrı aranır. API yanıtındaki `orchestration`, niyet,
kategori, sistem, öncelik, graph fact ve seçilen kaynak sayılarını içerir.
Direksiyon kontrolü kaybı gibi veri setinde açık geri çağırma kanıtı bulunan P0 güvenlik
soruları, küçük yerel modelin serbest üretimine bırakılmaz: kaynak metninden oluşturulan
`evidence_guard` yanıtı geri çağırma numarasını, farklı varyant uyarısını, VIN doğrulamasını
ve kesin teşhis olmayan olası nedenleri kaynak numaralarıyla verir.

## Testler

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
# Gerçek Neo4j testi (Docker açık ve main.py init çalıştırılmış olmalı):
$env:CARAGENT_INTEGRATION="1"
.\.venv\Scripts\python.exe -m pytest -q
```

Testler HTML tablo çıkarımı, Toyota kapsamı, kimlikler, metin bölme, manifest doğrulama, modelin kullanılamaması, geçersiz atıflar ve API girdilerini kontrol eder. Entegrasyon testi gerçek graph üzerinde tekrar yüklemeyi, araç/yıl izolasyonunu, güncellemeyi ve başarısız transaction'ın geri alınmasını kontrol eder; yalnız kendisinin oluşturduğu test belgelerini temizler.

## Sorun giderme

- `CreateProcess error=193`: PyCharm interpreter olarak `.venv\Scripts\python.exe` seçili olmalı.
- `Python installation interrupted`: Python 3.12 zaten kuruluysa PyCharm'da **Select existing** ile interpreter seçin; **download and install** satırını kullanmayın.
- Neo4j hazır değil: `docker compose ps`, `docker compose logs neo4j` ve `.env` bağlantı/parolasını kontrol edin. Mevcut Docker veri alanındaki parola `.env` değişikliğiyle otomatik güncellenmez.
- Kaynak bulunamıyor: yalnız içe aktarılan belgeler aranır. Model/yıl seçimini kontrol edin; sınırlı Türkçe sözlüğün dışındaki terimler için İngilizce sorgu deneyin.
- Görsel içinde bilgi var: metin çıkarıcı diyagramları okumaz; kaynak bağlantısını açın.

Durdurmak: `docker compose --profile llm stop`. Yeniden başlatmak: `docker compose --profile llm up -d`, ardından `main.py serve`. Kalıcı graph ve model dosyaları Docker volume'lerinde korunur.

Mimari, graph şeması ve yöntemin sınırları için [docs/architecture.md](docs/architecture.md) dosyasına bakın.
