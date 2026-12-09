#!/usr/bin/env python3
"""Veille d'offres d'emploi : notification ntfy + flux RSS (feed.xml)."""
import hashlib, json, os, re, time
import xml.etree.ElementTree as ET
from email.utils import formatdate
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

ETAT, FLUX = Path("etat.json"), Path("feed.xml")
TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
CARMEUSE_PAYS = "BE"  # mettre "" pour recevoir les offres du monde entier

http = requests.Session()
http.headers.update({
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0",
    "Accept-Language": "fr-BE,fr;q=0.9",
})

def get(url, **kw):
    r = http.get(url, timeout=30, **kw)
    r.raise_for_status()
    return r

def soupe(url):
    return BeautifulSoup(get(url).content, "html.parser")

def offre(ident, titre, url):
    return {"id": str(ident), "titre": " ".join(titre.split()), "url": url}

def empreinte(texte):
    return hashlib.sha256(texte.encode()).hexdigest()[:16]

def swalmec():
    url = "https://www.swalmec.be/recrutement/"
    zone = soupe(url).select_one(".entry-content")
    if zone is None:
        raise ValueError("structure de la page modifiée")
    textes = [" ".join(p.get_text().split()) for p in zone.find_all(["p", "li", "h2", "h3"])]
    return [offre(empreinte(t), t[:150], url) for t in textes if len(t) > 20]

def carmeuse():
    base = "https://ekiz.fa.em2.oraclecloud.com"
    api = (base + "/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
           "?onlyData=true&expand=requisitionList.secondaryLocations"
           "&finder=findReqs;siteNumber=CX,limit=200,sortBy=POSTING_DATES_DESC")
    liste = get(api).json()["items"][0]["requisitionList"]
    pays = sorted({str(j.get("PrimaryLocationCountry")) for j in liste})
    print(f"       Carmeuse : {len(liste)} offre(s) au total, pays : {pays}")
    return [offre(j["Id"], f'{j["Title"]} ({j.get("PrimaryLocation", "?")})',
                  f'{base}/hcmUI/CandidateExperience/en/sites/CX/job/{j["Id"]}')
            for j in liste
            if not CARMEUSE_PAYS or j.get("PrimaryLocationCountry") == CARMEUSE_PAYS]

def lhoist():
    hote = "https://lhoist.wd3.myworkdayjobs.com"
    res, debut = [], 0
    while True:
        for essai in range(4):  # Workday limite parfois les requêtes (erreur 429)
            r = http.post(hote + "/wday/cxs/lhoist/Careers/jobs", timeout=30,
                          headers={"Accept": "application/json"}, json={
                "appliedFacets": {"locations": ["ede9413b8618105b52431b989429d6bc"]},
                "limit": 20, "offset": debut, "searchText": ""})
            if r.status_code != 429 or essai == 3:
                break
            time.sleep(30 * (essai + 1))
        r.raise_for_status()
        page = r.json()["jobPostings"]
        res += [offre(j["externalPath"].rsplit("_", 1)[-1], j["title"],
                      hote + "/fr-FR/Careers" + j["externalPath"])
                for j in page if j.get("externalPath")]
        debut += 20
        if len(page) < 20 or debut >= 500:
            return res

def holcim():
    url = "https://jobs.holcim.be/jobs?region=Wallonie"
    res = {}
    for a in soupe(url).find_all("a", href=True):
        m = re.search(r"/jobs/(\d+)-", a["href"])
        if m:
            res[m[1]] = offre(m[1], a.get_text(" ", strip=True), urljoin(url, a["href"]))
    return list(res.values())

def heidelberg():
    data = get("https://heidelbergmaterialsbenelux.recruitee.com/api/offers/").json()
    def en_wallonie(o):
        lieux = [o] + (o.get("locations") or [])
        return any(str(l.get("state_code")).upper() == "WAL"
                   or "wallon" in str(l.get("state_name") or l.get("state")).lower()
                   for l in lieux)
    return [offre(o["id"], f'{o["title"]} ({o.get("city") or "Wallonie"})', o["careers_url"])
            for o in data["offers"] if en_wallonie(o)]

def exploroc():
    url = "https://exploroc.com/nos-offres/"
    res = {}
    for a in soupe(url).find_all("a", href=True):
        lien = urljoin(url, a["href"])
        if "/offres/" not in lien:
            continue
        h = a.find_previous(["h2", "h3"])
        lieu = a.find_previous(string=re.compile(r"Agence|Secteur"))
        titre = " - ".join(x for x in (h.get_text() if h else "Offre", str(lieu or "")) if x)
        res[lien] = offre(lien, titre, lien)
    return list(res.values())

def legros():
    # Pas de page emploi actuellement : on guette l'apparition d'un lien sur l'accueil
    url = "https://www.legrosdemolition.be/"
    liens = soupe(url).find_all("a", href=True)
    if not liens:
        raise ValueError("page d'accueil illisible")
    res = {}
    for a in liens:
        lien = urljoin(url, a["href"])
        texte = a.get_text(" ", strip=True)
        if re.search(r"emploi|\bjobs?\b|recrut|carri[eè]re|postul", lien + " " + texte, re.I):
            res[lien] = offre(lien, texte or "Nouvelle page emploi", lien)
    return list(res.values())

SOURCES = {"Swalmec": swalmec, "Carmeuse": carmeuse, "Lhoist": lhoist, "Holcim": holcim,
           "Heidelberg": heidelberg, "Exploroc": exploroc, "Legros": legros}

def notifier(titre, message, url):
    if TOPIC:
        requests.post("https://ntfy.sh/", timeout=30, json={
            "topic": TOPIC, "title": titre, "message": message, "click": url
        }).raise_for_status()

def ecrire_flux(articles):
    rss = ET.Element("rss", version="2.0")
    canal = ET.SubElement(rss, "channel")
    for k, v in (("title", "Veille emploi"), ("link", "https://github.com"),
                 ("description", "Nouvelles offres des employeurs suivis")):
        ET.SubElement(canal, k).text = v
    for a in articles:
        item = ET.SubElement(canal, "item")
        for k, v in (("title", a["titre"]), ("link", a["url"]), ("pubDate", a["date"])):
            ET.SubElement(item, k).text = v
        ET.SubElement(item, "guid", isPermaLink="false").text = a["guid"]
    ET.ElementTree(rss).write(FLUX, encoding="utf-8", xml_declaration=True)

def main():
    etat = json.loads(ETAT.read_text()) if ETAT.exists() else {}
    vues, erreurs = etat.setdefault("vues", {}), etat.setdefault("erreurs", {})
    articles = etat.setdefault("articles", [])
    for nom, lire in SOURCES.items():
        try:
            offres = lire()
            premiere_fois = nom not in vues
            connues = set(vues.get(nom, []))
            for o in offres:
                if o["id"] in connues:
                    continue
                if not premiere_fois:
                    titre = f"{nom} : {o['titre']}"
                    notifier(f"Nouveau chez {nom}", o["titre"], o["url"])
                    articles.insert(0, {"titre": titre, "url": o["url"],
                                        "date": formatdate(usegmt=True),
                                        "guid": f"{nom}-{o['id']}"})
                connues.add(o["id"])
            vues[nom] = sorted(connues)
            erreurs[nom] = 0
            print(f"OK     {nom}: {len(offres)} élément(s)")
        except Exception as e:
            erreurs[nom] = erreurs.get(nom, 0) + 1
            print(f"ERREUR {nom}: {e}")
            if erreurs[nom] == 3:
                try:
                    notifier(f"Veille {nom} en panne", str(e)[:200], "https://github.com")
                except requests.RequestException:
                    pass
    del articles[200:]
    ETAT.write_text(json.dumps(etat, ensure_ascii=False, indent=1))
    ecrire_flux(articles)

if __name__ == "__main__":
    main()
