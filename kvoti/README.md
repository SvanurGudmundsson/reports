# Kvóti og landanir

[Gagnarannsóknir Bláa hagkerfisins](https://www.arcticeconomy.com/gagnaranns%C3%B3knir) sýna útgerðir, skip, úthlutun, aflamark, landanir, tegundir og hafnir. Bláa hagkerfið ber ábyrgð á úrvinnslu gagnanna frá Fiskistofu.

## Dagleg uppfærsla

[GitHub Actions](https://github.com/SvanurGudmundsson/reports/actions/workflows/kvoti.yml) áætlar fyrstu keyrslu á miðnætti að íslenskum tíma (00:00 UTC). Kl. 05:23 og 08:23 er athugað hvort staðfest skrá hafi þegar verið birt þann dag. Ef hana vantar er reynt aftur. Upphafstími getur færst til vegna álags. Velja má **Run workflow** á main til að endurtaka vinnsluna handvirkt.

- [Staða síðustu uppfærslu](https://raw.githubusercontent.com/SvanurGudmundsson/reports/refs/heads/kvoti-gogn/kvoti/data/status.json) geymir tíma í UTC, dagsetningar, samtölur, SHA-256 gátsummu og tilvísun í rétta útgáfu.
- [Gagnaskrár](https://github.com/SvanurGudmundsson/reports/tree/kvoti-gogn/kvoti/data) eru á sérstakri grein. Skráin latest.json geymir landanir eftir mánuðum og kvóta eftir fiskveiðiárum. Í archive eru samtölur fyrir allt tímabilið frá 1. janúar 2025. Í summary eru sambærilegar tölur frá upphafi fiskveiðiárs til síðasta heila dags og fyrir sömu daga ári fyrr. Hver tafla er JSON á UTF-8 sniði, þjöppuð með gzip og kóðuð með Base64. Öll magngildi í skránni eru í kg.
- Fyrri gögn haldast óbreytt ef uppfærsla mistekst. Ef síðasta uppfærsla er eldri en 38 klukkustunda sýnir vefurinn viðvörun. Ef ekki næst í þjónustuna getur vafrinn sýnt síðustu staðfestu tölur úr skyndiminni eða afritið sem fylgir síðunni.

## Heimildir og túlkun

[Löndunarskrá](https://gogn.fiskistofa.is/veidar/aflaupplysingar/landanir) nær frá 1. janúar 2025 til loka síðasta heila dags við uppfærslu. Yfirlitið sýnir sjálfkrafa afla frá áramótum og samanburð við sömu daga ári fyrr. Velja má almanaksár, fiskveiðiár, mánuð eða eigin dagsetningar. Báðir dagar teljast með. Samanburður birtist þegar öll gögn fyrir sama tímabil ári fyrr eru tiltæk. Við hlaupár miðast samanburður 29. febrúar við 28. febrúar ef fyrra ár er ekki hlaupár. Magn er óslægður afli upp úr sjó. Landanir án skráðs magns og langreyðar sem skráðar eru í stykkjum eru undanskildar. Vísað er í komunúmer skips þegar skip landar oftar en einu sinni á sama degi. Vinnslan ber saman tegundir, magn og fjölda færslna og stöðvast ef gögnin ganga ekki upp.

[Aflastöðulisti](https://gogn.fiskistofa.is/veidar/aflastada/aflastodulisti) nær til stofna innan landhelginnar sem fylgja fiskveiðiárinu. Afli til aflamarks og óslægður afli eru aðskildar stærðir. Staða er sannreynd á hverju skipi og fyrir hverja tegund. Tala fyrra fiskveiðiárs miðast við lok þess árs.

[Skipasaga](https://gogn.fiskistofa.is/veidar/aflastada/einstokskip) tengir landanir við skráð útgerðarfélag á löndunardegi. Kvóti er flokkaður eftir skráðri útgerð við lok fyrra fiskveiðiárs eða á sóknardegi. Skráðar útgerðir geta verið aðrar en eigendur skipa. Eingöngu heiti auðkenndra félaga birtast. Önnur skip telja í samtölum.

Vinnslan sækir yfirstandandi mánuð í heild við hverja daglega uppfærslu og fyrri mánuð eftir þörfum svo minnst tvær síðustu vikur séu endurskoðaðar. Eldri mánuðir eru yfirfarnir til skiptis á fjögurra vikna fresti. Skráning virkra skipa er yfirfarin vikulega og nýjum skipum er flett upp strax. Aflamark fyrra fiskveiðiárs er yfirfarið á sunnudögum.

## Prófanir og rekstur

Keyra má **python kvoti/update.py SLÓÐ** með Python 3.11 eða nýrri og requests. Mappan geymir þrjár gagnaskrár fyrri keyrslu. Keyrsla úr tómri möppu getur tekið langan tíma. Í staðbundnum prófunum er ráðlegt að vinna með afrit af gagnagreininni utan skýjasamstillingar. Stöðuskráin fær tilvísun í staðfesta útgáfu við birtingu í GitHub Actions.
