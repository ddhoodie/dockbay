# dockbay

Pojednostavljeni registar Docker slika. Veb-aplikacija u kojoj korisnici objavljuju repozitorijume slika, tagove, organizacije i pretražuju javni katalog.

## Tim


- Veljko Joksović R2 33/2026 (vjoksovic)
- Uroš Đošić R2 23/2026 (nerongerik)
- Viktor Srbljin R2 2/2026 (ddhoodie)


## Model

Početni dijagram klasa je u [docs/domain-model.puml](docs/domain-model.puml). Dopunjava se kako model bude rastao.

## Pokretanje

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
py manage.py migrate
py manage.py test
py manage.py runserver
```

Pre prvog pokretanja Docker stacka potrebno je jednokratno pokrenuti `prepare` kontejner za Harbor. On generiše `harbor/data/` direktorijum (sertifikate, tajne ključeve i bazu sa odgovarajućim dozvolama) i nalazi se pod `setup` profilom, pa ga redovan `docker compose up` ne pokreće svaki put:

```powershell
docker compose --profile setup run --rm --build prepare
```

Nakon inicijalizacije (i pri svakom narednom pokretanju), ceo stack, uključujući Harbor, diže se iz ovog direktorijuma:

```powershell
docker compose up --build
```

Sajt ostaje na http://127.0.0.1/. Harbor je na http://127.0.0.1:8080/. Prijava u Harbor je `admin`, lozinka `Harbor12345`. Pre prvog `docker push` na taj registry, u Docker Engine JSON treba dodati `"insecure-registries": ["localhost:8080"]` i restartovati Docker Desktop.

## Harbor kao izvor istine

Repozitorijumi, slike, tagovi i metapodaci (veličina, digest, OS/arhitektura, vreme push-a) se ne čuvaju u Dockbay bazi. Dockbay ih čita i menja uživo preko Harbor REST API-ja (`/api/v2.0`) sa HTTP Basic Auth admin nalogom.

U `.env` fajlu u korenu projekta (vidi `.env.example`, fajl je u `.gitignore`) podešava se:

```
HARBOR_URL=http://localhost:8080
HARBOR_USER=admin
HARBOR_PASSWORD=Harbor12345
HARBOR_PUBLIC_HOST=localhost:8080
```

U `docker compose` okruženju `HARBOR_URL` je `http://proxy:8080`, a `HARBOR_USER` i `HARBOR_PASSWORD` se uzimaju iz `.env` (podrazumevano `admin` / `Harbor12345`).

- Registracija (`/register/`) pravi korisnika u Dockbay bazi i istog korisnika u Harboru (`POST /users`), kao i njegov lični projekat sa istim imenom (`POST /projects`, privatan) u kojem je on administrator. Isto važi za administratore koje dodaje superadmin. Lozinka se šalje i Harboru, pa isti kredencijali rade za `docker login localhost:8080`. Promena lozinke se takođe prenosi u Harbor. Ako Harbor odbije nalog (npr. slaba lozinka), registracija se poništava. Korisničko ime mora biti ispravno ime Harbor projekta (mala slova, cifre, `.` `_` `-`).
- Organizacija se u Harboru pravi kao projekat sa istim imenom (`public` kvačica određuje vidljivost); vlasnik je administrator projekta, a članovi se dodaju kao developeri. Deaktivacija organizacije briše i Harbor projekat sa svim repozitorijumima.
- Repozitorijum nastaje sa `docker push localhost:8080/<projekat>/<slika>:<tag>` ili preko forme na sajtu. Brisanje repozitorijuma i taga na sajtu zove odgovarajući `DELETE` na Harboru. Opis i vidljivost (`Public`) podešavaju se za svaki repozitorijum pojedinačno; Harbor projekat ostaje javan dok god ima makar jedan javni repozitorijum (pa `docker pull` na nivou Harbora ne pravi razliku između repozitorijuma istog projekta).
- Zvanični repozitorijumi su oni iz Harbor projekta `library`; menjaju ih samo administratori.
- Explore, tuđi pregled repozitorijuma i zvezdice na profilu gledaju vidljivost pojedinačnog repozitorijuma.

U Dockbay bazi ostaju samo korisnički nalozi, organizacije i članstva, značke korisnika, vidljivost repozitorijuma (`RepositoryVisibility`: `projekat/repozitorijum` + `public`) i zvezdice (`Star`: korisnik + `projekat/repozitorijum`).

Običan korisnik može da označi zvezdicom javni repozitorijum koji nije njegov i koji ne pripada organizaciji čiji je član. Stranica repozitorijuma prikazuje broj zvezdica, a označeni repozitorijumi se prikazuju na korisničkom profilu.

Običan nalog se pravi na http://127.0.0.1/register/. Taj nalog nije administrator.

Slike organizacija se čuvaju u lokalnom `media/` direktorijumu, koji razvojni server služi samo kada je uključen `DEBUG`.

Pri prvom `migrate` nastaje nalog `superadmin`. Lozinka je u `superadmin_password.txt` u korenu projekta. Pri prvoj prijavi mora da se promeni. Dok se ne promeni, ostale stranice su zatvorene. Posle promene, samo taj nalog može da doda drugog administratora na http://127.0.0.1:8000/administrators/new/

Health provera: http://127.0.0.1:8000/health/

## Logovi

Operativni ishodi HTTP zahteva zapisuju se u `dockbay.log` u korenu projekta. Putanja se po potrebi menja promenljivom okruženja `DOCKBAY_LOG_FILE`. Elasticsearch adresa se podešava promenljivom `ELASTICSEARCH_URL` (podrazumevano `http://localhost:9200`).

Svaki red sadrži vreme, nivo, logger, metod, putanju bez query parametara i status, na primer: `2026-11-13T10:15:22+0000 INFO dockbay.requests request completed method=GET path=/health/ status=200`. `*.log` datoteke Git ignoriše.

Proces za periodično slanje novih redova u Elasticsearch mora da radi uz veb-aplikaciju: `python manage.py ship_logs`. Jedan ciklus za ručnu proveru pokreće se komandom `python manage.py ship_logs --once`. Pozicija uspešno poslatog paketa čuva se u Git-ignorisanoj checkpoint datoteci uz log.

Administratori pretražuju logove na http://127.0.0.1:8000/administrators/logs/. Upit prihvata nivoe `info`, `warning` i `error`, običnu reč, frazu u navodnicima, `word:error` za rezervisanu reč, stroge granice `before:<timezone-aware-ISO-8601>` i `after:<timezone-aware-ISO-8601>`, kao i operatore `NOT`, `AND`, `OR` i zagrade (tim redosledom prioriteta). Primer: `(warning OR error) AND "error occured"`. Vremenski primer: `error AND after:2026-11-13T10:00:00+01:00`.

Testovi se pokreću i na svakom pull requestu ka `develop` (`.github/workflows/pr-develop.yml`). Lokalno i u CI aplikacija koristi SQLite jer je `UKS_TEST_DB` podrazumevano `ON`.
