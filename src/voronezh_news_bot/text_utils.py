"""Утилиты очистки текста, фильтрации по Воронежу, антидублирования и форматирования постов."""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from difflib import SequenceMatcher
from html.parser import HTMLParser
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from .models import NewsItem

_TRACKING_PARAMS = frozenset({
    "fbclid",
    "gclid",
    "yclid",
    "ysclid",
    "_openstat",
    "from",
    "ref",
    "referrer",
    "rs",
})

_BLOCK_BREAK_TAGS = frozenset({"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"})
_SKIP_CONTENT_TAGS = frozenset({"script", "style", "noscript"})

_RE_MULTI_SPACE = re.compile(r"[ \t\r\f\v]+")
_RE_MULTI_NEWLINE = re.compile(r"\n{3,}")
_RE_WORD = re.compile(r"[a-zа-я0-9]+", re.IGNORECASE)

_DEDUP_STOPWORDS = frozenset({
    "в", "во", "на", "по", "из", "за", "от", "до", "для", "под", "над", "при",
    "о", "об", "обо", "и", "а", "но", "или", "что", "как", "к", "ко", "с", "со",
    "у", "не", "ни", "ли", "бы", "же", "это", "этот", "эта", "эти", "того", "его",
    "ее", "их", "свой", "своя", "свое", "свои", "своем", "своей", "своих",
    "стал", "стала", "стали", "стало", "станет", "станут",
    "было", "были", "была", "был", "быть", "будет", "будут",
    "может", "могут", "после", "перед", "через", "между", "более", "менее", "около",
    "без", "два", "две", "три", "уже", "еще", "все", "всех", "всей", "также",
    "пока", "лишь", "только", "очень", "снова", "опять", "часть", "частично",
    "несколько", "много", "ряде", "один", "одна", "одно",
    "область", "области", "областной", "областного", "областном", "областная",
    "район", "районе", "района", "району", "районы", "районов",
    "город", "городе", "города", "городу", "городом", "городам", "городов",
    "городской", "городского", "городском",
    "стране", "страны", "страну", "россии", "россия",
    "горожан", "горожане", "горожанам", "жители", "жителей", "жителям", "житель",
    "одном", "одной", "масштабное", "масштабный", "числе", "связаны", "связана",
    "проведут", "пройдет", "прошел", "прошла", "устроил", "устроила", "устроили",
    "попадут", "попали", "попасть", "введет", "введут", "ввели",
    "вошел", "вошла", "вошли", "коснутся", "касается",
    "известный", "известная", "известные", "почетный", "почетная", "вине",
    "предупреждаем", "внимание", "итоги", "неделю", "недели",
    "фото", "видео", "рассказали", "рассказал", "рассказала", "рассказывают",
    "сообщили", "сообщил", "сообщила", "сообщают", "предупредили", "предупредил",
    "предупредила", "предупреждают", "заявили", "заявил", "заявила",
    "отметили", "отметил", "отметила", "напомнили", "напомнил", "напомнила",
    "выяснили", "выяснилось", "оказалось", "назвали", "появилась", "появился", "появились",
    "опубликовали", "показали", "поделились",
})

# Признаки города Воронежа (городские топонимы, учреждения, клубы, администрация)
_CITY_EXPLICIT_PATTERNS = (
    re.compile(r"\bворонеж[ауе]?(?:ом)?\b"),
    re.compile(r"\bворонежц(?:ы|ев|ам|ами|ах|а|у|ем|е)?\b"),
    re.compile(r"\bворонежанк(?:а|и|у|ой|е)?\b"),
    re.compile(r"\b(?:врн|vrn)\b"),
    re.compile(r"\b(?:мэр(?:ия|ом|а|у)?\s+воронеж|администраци\w*\s+(?:города\s+)?воронеж|гордум\w*)"),
    re.compile(r"\b(?:коминтерновск|левобережн|железнодорожн)\w*\s+район"),
    re.compile(r"\b(?:ленинск|советск|центральн)\w*\s+район\w*\s+воронеж"),
    re.compile(
        r"\b(?:шилово|масловка|придонск|тенист|подгорн\w*|адмиралтейск\w*\s+площад|"
        r"чернавск\w*\s+мост|северн\w*\s+мост|вогрэс|остужев|плехановск|кольцовск|"
        r"проспект\w*\s+революции|московск\w*\s+проспект|воронежск\w*\s+водохранилищ|"
        r"парк\w*\s+орленок|алые\s+паруса|вгу|вгту|вгму|вгау|вгуит)\b"
    ),
    re.compile(r"(?:«|\")?(?:факел|буран)(?:»|\")?"),
)

# Слово «воронежский» в сочетании с городскими объектами/субъектами
_CITY_ADJECTIVE_PATTERN = re.compile(
    r"\bворонежск\w+\s+(?!област|район|село|деревн|посел|хутор|губернатор|регион)"
    r"(?:город|мэр|трасс|улиц|школ|лице|больниц|поликлиник|театр|музе|парк|"
    r"маршрут|автобус|троллейбус|водител|врач|полиц|суд|клуб|команд|вуз|"
    r"университет|завод|предприят|компани|бизнес|такси|жител|депутат)"
)

# Города и районы Воронежской области (для region-фильтра и отсечения чисто районных новостей в city-режиме)
_OBLAST_ONLY_MARKERS = (
    "воронежской области",
    "воронежская область",
    "воронежскую область",
    "воронежском районе",
    "лиски",
    "лискинск",
    "острогож",
    "борисоглеб",
    "россош",
    "нововоронеж",
    "семилук",
    "рамон",
    "новая усмань",
    "новоусман",
    "бобровск",
    "павловск",
    "бутурлинов",
    "калачеев",
    "калач",
    "кантемиров",
    "аннинск",
    "эртиль",
    "хохольск",
    "репьев",
    "нижнедевиц",
    "талов",
    "грибанов",
    "поворин",
    "петропавлов",
    "богучар",
    "верхнемамон",
    "каширск",
    "подгорен",
    "ольховат",
    "верхнехав",
    "терновск",
    "воробьев",
    "панинск",
)

# (ключевые основы, эмодзи, человекочитаемый хэштег/бейдж темы)
_TOPIC_RULES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (
        ("опроверж", "фейк", "вброс", "неподтвержд", "непроверен", "осторожн", "гололед", "шторм"),
        "⚠️",
        "Предупреждение",
    ),
    (
        ("происшеств", "чп", "криминал", "пожар", "взрыв", "обруш", "эвакуац", "мчс", "пропав", "погиб"),
        "🚨",
        "Происшествия",
    ),
    (
        ("жкх", "отоплен", "водоснаб", "водовод", "котельн", "теплосет", "тепло",
         "холодной воды", "горячей воды", "без воды", "без света", "отключ", "рвк"),
        "🏙",
        "ЖКХ",
    ),
    (("дтп", "авар", "столкнов", "гибдд", "сбил", "врезал"), "🚨", "ДТП"),
    (("перекро", "перекрыт", "проезд", "движен", "светофор", "дорог", "мост", "разметк"), "🚨", "Дороги"),
    (("транспорт", "автобус", "маршрут", "трамва", "троллейбус", "вокзал", "электрич", "поезд"), "🏙", "Транспорт"),
    (("хоккей", "буран", "спорт", "футбол", "факел", "матч", "турнир", "чемпион"), "🏙", "Спорт"),
    (
        ("бизнес", "экономик", "финанс", "инвестиц", "завод", "предприят", "цен",
         "ставк", "ипотек", "налог", "пенси", "мрот", "выплат", "пособи", "инфляц"),
        "🏙",
        "Экономика",
    ),
    (("недвижим", "строит", "застрой", "дом"), "🏙", "Строительство"),
    (("благоустр", "парк", "сквер", "набережн", "озелен"), "🏙", "Благоустройство"),
    (
        ("власт", "политик", "мэр", "губернатор", "дума", "госдум",
         "правительств", "президент", "закон", "указ", "бюджет", "прокуратур", "суд"),
        "📰",
        "Власть",
    ),
    (("культур", "театр", "выставк", "концерт", "фестивал", "музе", "праздн"), "🏙", "Культура"),
    (("образован", "школ", "университ", "вгу", "вгту", "вгму", "студент", "ученик"), "🏙", "Образование"),
    (("медицин", "здоров", "больниц", "поликлиник", "врач", "орви", "грипп"), "🏙", "Медицина"),
    (("погод", "мороз", "снег", "дожд", "ветер", "температур"), "🏙", "Погода"),
    (("эколог", "водохранилищ", "природ", "лес"), "🏙", "Экология"),
    (("открыл", "запустил", "восстановил", "возобновил", "подтвердил", "подтвержден"), "✅", "Подтверждено"),
    (("город", "обществ", "воронеж"), "🏙", "Город"),
)

_IMPORTANCE_POSITIVE_RULES: tuple[tuple[str, int, re.Pattern[str]], ...] = (
    (
        "ЧС/безопасность",
        4,
        re.compile(
            r"\b(?:мчс|взрыв\w*|пожар\w*|"
            r"сгорел\w*|эвакуац\w*|погиб\w*|скончал\w*|пострадал\w*|чп|чс|"
            r"угроз\w*\s+нападен\w*|обруш\w*)\b|пропа\w+\s+без\s+вести|поиск\w+\s+пропав"
        ),
    ),
    (
        "ЖКХ/отключения",
        4,
        re.compile(
            r"без\s+(?:холодн\w*\s+|горяч\w*\s+|питьев\w*\s+)?(?:отоплен\w*|воды|света|тепла|газа|электричеств\w*)|"
            r"(?:холодн\w*\s+|горяч\w*\s+)?(?:отоплен\w*|вод\w*|свет\w*|тепл\w*|газ\w*|гвс)"
            r"(?:\s+и\s+(?:отоплен\w*|вод\w*|свет\w*|тепл\w*))?\s+отключ\w*|"
            r"отключ\w*\s+(?:холодн\w*\s+|горяч\w*\s+)?"
            r"(?:отоплен\w*|вод\w*|свет\w*|тепл\w*|газ\w*|электричеств\w*|гвс)|"
            r"ограничен\w*\s+(?:подачи\s+)?(?:холодн\w*\s+|горяч\w*\s+)?"
            r"(?:водоснабж\w*|теплоснабж\w*|вод\w*)|"
            r"коммунальн\w*\s+авари\w*|прорыв\w*\s+труб|утечк\w*\s+на\s+(?:водовод|теплосет)|"
            r"аварийн\w*\s+(?:дом|состоян|работ\w*\s+на\s+(?:водовод|сет))|капремонт\w*"
        ),
    ),
    (
        "транспорт/дороги",
        3,
        re.compile(
            r"\b(?:перекроют|перекрыт\w*|пробк\w*|дтп|сбил[аи]?|врезалс\w*|тариф\w*|"
            r"автобус\w*|трамва\w*|троллейбус\w*|маршрутк\w*)\b|"
            r"(?:огранич\w*|запрет\w*)\s+(?:парковк\w*\s+и\s+)?движен|"
            r"движен\w*\s+запрет\w*|отмен\w*\s+(?:электрич\w*|рейс\w*|автобус\w*|маршрут\w*)|"
            r"график\w*\s+электрич\w*|массов\w*\s+проверк\w*\s+(?:водител|на\s+дорогах)"
        ),
    ),
    (
        "власть/суд/предупреждения",
        3,
        re.compile(
            r"\b(?:прокуратур\w*|следственн\w*|фсб|уголовн\w*|приговор\w*|арест\w*|"
            r"взыска\w*|изъять|обыск\w*|задержа\w*|концесси\w*|бюджет\w*|оруж\w*|"
            r"млрд|миллион\w*|млн|министр\w*)\b|предупредил\w*\s+о\s+(?:мошенник|вирус|угроз|опасност)|"
            r"мошенник\w*\s+предупредил|радар\w*\s+тревог|приложен\w*-радар\w*|троян|"
            r"массов\w*\s+драк|масштабн\w*\s+рейд|мэр\w*\s+воронежа"
        ),
    ),
    (
        "город/погода/здоровье",
        2,
        re.compile(
            r"резко\s+похолода|мороз\w*|снегопад\w*|гололед\w*|ледян\w*\s+дожд|шторм\w*|"
            r"заболел\w*\s+орви|\b(?:орви|грипп|карантин)\b|цены\s+на\s+топливо|"
            r"топливн\w*\s+кризис|очеред\w*\s+на\s+азс|выпускн|последн\w*\s+звонк|"
            r"камер\w*\s+видеонаблюден|уборк\w*\s+и\s+обработк\w*\s+улиц|прекратил\w*\s+работу|"
            r"рвк-воронеж|построит\s+комплекс"
        ),
    ),
    (
        "спорт_итоги",
        2,
        re.compile(
            r"(?:факел|буран).*(?:обыграл|разгромил|уступил|проиграл|вышел\s+в|побед)|"
            r"(?:обыграл|разгромил|уступил|проиграл|побед).*(?:факел|буран)"
        ),
    ),
    (
        "праздник",
        2,
        re.compile(
            r"\b(?:день\s+города|день\s+победы|день\s+россии|день\s+народного\s+единства|"
            r"день\s+защитника\s+отечества|день\s+защиты\s+детей|день\s+матери|"
            r"день\s+освобождения\s+воронежа|8\s+марта|9\s+мая|маслениц\w*|пасх\w*|"
            r"новогодн\w*\s+(?:программ|площад|салют|гулян)|"
            r"праздничн\w*\s+(?:программ|салют|мероприят)|салют\w*\s+в\s+воронеже)\b"
        ),
    ),
)

_IMPORTANCE_NEGATIVE_TITLE_RULES: tuple[tuple[str, int, re.Pattern[str]], ...] = (
    (
        "дайджест/гороскоп",
        -6,
        re.compile(
            r"топ\s+самых\s+читаемых|картина\s+дня|чем\s+запомнил.*недел|"
            r"что\s+произошло\s+за\s+(?:день|неделю)|главные\s+новости\s+(?:дня|к\s+этому\s+часу)|"
            r"итоги\s+недели|дайджест|гороскоп|открытк|куда\s+сходить|подборк|розыгрыш|промокод"
        ),
    ),
    (
        "светское/вирус/продажи",
        -5,
        re.compile(
            r"поздравил|юбиле|\d+-лети|призналс\w*\s+в\s+ненависти|высказалс\w*\s+о\s+песн|"
            r"котик|забавы\s+кота|роботу-доставщику|робота-доставщика|на\s+грани\s+безумия|"
            r"выставили\s+на\s+продажу|решили\s+продать|снизил\w*\s+цен|выиграл\w*\s+торг|"
            r"тезк\w*\s+налогового|пригласили\s+на\s+концерт|нейроискусств|создай\s+будущее"
        ),
    ),
    (
        "мелкий_пиар/советы",
        -4,
        re.compile(
            r"агитбригад|недел\w*\s+психологи|в\s+реальных\s+профессиях|конкурс\w*|"
            r"диктант\w*|выставк\w*|фильм\s+о\b|тифлокомментирован|зарядка\s*[–-]\s*в\s+школу|"
            r"активное\s+долголетие|прием\s+граждан|выполнил\s+наказ|"
            r"удостоились\s+наград|подать\s+заявки\s+на\s+премию|стал\s+номинантом|"
            r"юрист\s+объяснила|эксперты\s+оценили|врач\s+объяснил|психолог\s+рассказал|"
            r"синоптики\s+рассказали|о\s+погоде\s+на\s+\d+|выросли\s+на\s+\d+%|"
            r"координационный\s+совет|будет\s+судить\s+игру|расписание\s+мероприятий|"
            r"новые\s+правила\s+торговли"
        ),
    ),
)

_IMPORTANCE_NEGATIVE_ANY_RULES: tuple[tuple[str, int, re.Pattern[str]], ...] = (
    ("реклама", -6, re.compile(r"\berid\b|рекламн\w*\s+материал|на\s+правах\s+рекламы")),
)

# Якоря общероссийских новостей федерального масштаба
_NATIONAL_ANCHOR_PATTERN = re.compile(
    r"\b(?:"
    r"путин\w*|мишустин\w*|президент\w*\s+рф|правительств\w*\s+рф|кабмин\w*|"
    r"госдум\w*|совфед\w*|совет\w*\s+федерации|кремл\w*|"
    r"центробанк\w*|банк\w*\s+россии|цб(?:\s+рф)?|"
    r"минфин\w*|минтруд\w*|минздрав\w*|минстро\w*|минпросвещ\w*|минобрнаук\w*|"
    r"минцифр\w*|минэк\w*|минпромторг\w*|минсельхоз\w*|минтранс\w*|"
    r"фнс|фссп|фас|роскомнадзор\w*|роспотребнадзор\w*|росреестр\w*|росавиац\w*|ржд|"
    r"верховн\w*\s+суд\w*|конституционн\w*\s+суд\w*|генпрокуратур\w*|ск\s+россии|мвд\s+россии|мчс\s+россии|"
    r"в\s+россии|по\s+россии|по\s+всей\s+россии|по\s+всей\s+стране|"
    r"россиян\w*|граждан\w*\s+рф|жител\w*\s+россии|федеральн\w*|общероссийск\w*|"
    r"госуслуг\w*|законопроект\w*|подписал\w*\s+закон|принял\w*\s+закон|подписал\w*\s+указ|"
    r"вступ\w+\s+в\s+силу|мрот|прожиточн\w*\s+минимум|маткапитал\w*|материнск\w*\s+капитал\w*|"
    r"ключев\w*\s+ставк\w*|индексац\w*|пенси[яиюей]\w*|семейн\w*\s+ипотек\w*|"
    r"утильсбор\w*|осаго|егэ|огэ"
    r")\b"
)

_NATIONAL_CITIZEN_IMPACT_PATTERN = re.compile(
    r"\b(?:"
    r"закон\w*|законопроект\w*|указ\w*|госдум\w*|совфед\w*|правительств\w*|путин\w*|мишустин\w*|"
    r"цб|центробанк\w*|банк\w*\s+россии|ключев\w*\s+ставк\w*|"
    r"мрот|прожиточн\w*|пенси\w*|индексац\w*|пособи\w*|маткапитал\w*|выплат\w*|льгот\w*|"
    r"ипотек\w*|налог\w*|ндфл|ндс|тариф\w*|утильсбор\w*|осаго|пдд|штраф\w*|"
    r"госуслуг\w*|егэ|огэ|в\s+россии|по\s+всей\s+россии|по\s+всей\s+стране|россиян\w*"
    r")\b"
)

_NATIONAL_REJECT_SPORTS_PATTERN = re.compile(
    r"\b(?:"
    r"матч\w*|турнир\w*|чемпионат\w*|суперлиг\w*|кхл|рпл|нхл|нба|уефа|фифа|"
    r"лиг\w*\s+чемпионов|куб\w*\s+россии|обыграл\w*|уступил\w*|проиграл\w*|разгромил\w*|"
    r"серия\s+побед|буллит\w*|волейбол\w*|футбол\w*|хокке[йяю]|теннис\w*|фигурист\w*"
    r")\b"
)

_OTHER_REGION_HEADLINE_PATTERN = re.compile(
    r"\b(?:"
    r"москв\w*|московск\w*|столичн\w*|собянин\w*|внуково|домодедово|шереметьево|жуковск\w*|"
    r"петербург\w*|спб|ленинградск\w*|подмосков\w*|беглов\w*|"
    r"якут\w*|татарстан\w*|казан\w*|краснодар\w*|кубан\w*|сочи|"
    r"екатеринбург\w*|свердловск\w*|новосибирск\w*|ростов\w*|самар\w*|саратов\w*|"
    r"омск\w*|перм\w*|челябинск\w*|волгоград\w*|уф[аеу]\b|башкир\w*|"
    r"калининград\w*|владивосток\w*|хабаровск\w*|иркутск\w*|красноярск\w*|нижегород\w*|"
    r"белгород\w*|курск\w*|брянск\w*|тул[аеуы]\b|липецк\w*|тамбов\w*"
    r")\b"
)

_NATIONAL_POSITIVE_RULES: tuple[tuple[str, int, re.Pattern[str]], ...] = (
    (
        "власть/законы",
        3,
        re.compile(
            r"\b(?:путин\w*|мишустин\w*|президент\w*\s+рф|правительств\w*|кабмин\w*|"
            r"госдум\w*|совфед\w*|совет\w*\s+федерации|центробанк\w*|банк\w*\s+россии|цб(?:\s+рф)?|"
            r"законопроект\w*|подписал\w*\s+закон|принял\w*\s+закон|подписал\w*\s+указ|вступ\w+\s+в\s+силу)\b"
        ),
    ),
    (
        "экономика/выплаты",
        3,
        re.compile(
            r"\b(?:ключев\w*\s+ставк\w*|"
            r"мрот|прожиточн\w*\s+минимум|пенси[яиюей]\w*|маткапитал\w*|материнск\w*\s+капитал\w*|"
            r"пособи[еяй]\w*|индексац\w*|ипотек\w*|налог\w*|ндфл|ндс|утильсбор\w*|"
            r"инфляц\w*|тариф\w*\s+жкх|осаго|выходн\w*\s+дн\w*|праздничн\w*\s+дн\w*)\b"
        ),
    ),
    (
        "общероссийские правила",
        2,
        re.compile(
            r"\b(?:в\s+россии|по\s+всей\s+россии|по\s+всей\s+стране|россиян\w*|граждан\w*\s+рф|"
            r"госуслуг\w*|пдд|егэ|огэ|штраф\w*|новые\s+правила|"
            r"минфин\w*|минтруд\w*|минздрав\w*|минпросвещ\w*|минцифр\w*|минстрой\w*|"
            r"фнс|фас|роскомнадзор\w*|роспотребнадзор\w*|верховн\w*\s+суд\w*)\b"
        ),
    ),
    (
        "крупное событие РФ",
        2,
        re.compile(
            r"\b(?:федеральн\w*\s+(?:бюджет|программ|выплат|льгот|закон)|"
            r"общероссийск\w*|чрезвычайн\w*\s+ситуац|масштабн\w*\s+сбо\w*)\b"
        ),
    ),
)

_NATIONAL_NEGATIVE_TITLE_RULES: tuple[tuple[str, int, re.Pattern[str]], ...] = (
    (
        "комментарий/мнение",
        -4,
        re.compile(
            r"\b(?:депутат|сенатор|политолог|аналитик|военкор|эксперт|диетолог|психолог)\b|"
            r"\b(?:макрон|трамп|байден|шольц|стармер|рубио|эрдоган|орбан)\w*\b|"
            r"\b(?:наградил\w*|объявил\w*\s+благодарност\w*|вручил\w*\s+(?:верительные\s+грамоты|наград\w*))\b"
        ),
    ),
    (
        "другой регион",
        -4,
        _OTHER_REGION_HEADLINE_PATTERN,
    ),
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l in _SKIP_CONTENT_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and tag_l in _BLOCK_BREAK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in _SKIP_CONTENT_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and tag_l in _BLOCK_BREAK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        joined = "".join(self._chunks).replace("\xa0", " ")
        lines = [_RE_MULTI_SPACE.sub(" ", line).strip() for line in joined.splitlines()]
        text = "\n".join(line for line in lines if line)
        return _RE_MULTI_NEWLINE.sub("\n\n", text).strip()


class _ImageExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.candidates: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "img":
            return
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
        for key in ("src", "data-src", "data-original"):
            val = attr_map.get(key, "")
            if val and not val.startswith("data:"):
                self.candidates.append(val)
                break


def strip_html(raw: str | None) -> str:
    """Очищает HTML-разметку, декодирует сущности и нормализует пробелы."""
    if not raw:
        return ""
    parser = _TextExtractor()
    parser.feed(raw)
    parser.close()
    return parser.get_text()


def extract_first_image_url(raw_html: str | None, base_url: str = "") -> str | None:
    """Извлекает URL первого подходящего изображения из HTML-фрагмента."""
    if not raw_html:
        return None
    parser = _ImageExtractor()
    parser.feed(raw_html)
    parser.close()
    for src in parser.candidates:
        lower = src.lower()
        if any(skip in lower for skip in (".svg", "1x1", "pixel", "counter", "favicon")):
            continue
        resolved = urljoin(base_url, src) if base_url else src
        if resolved.startswith(("http://", "https://")):
            return resolved
    return None


def normalize_url(url: str | None) -> str:
    """Приводит URL к каноническому виду (без UTM-меток и лишних слэшей) для дедупликации."""
    if not url:
        return ""
    raw = url.strip()
    parts = urlsplit(raw)
    if not parts.scheme or not parts.netloc:
        return raw

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    path = parts.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    netloc = parts.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    return urlunsplit((
        parts.scheme.lower(),
        netloc,
        path,
        urlencode(filtered_query),
        "",
    ))


def encode_media_url(url: str) -> str:
    """Корректно кодирует кириллицу и пробелы в URL медиафайла для HTTP-запросов."""
    parts = urlsplit(url.strip())
    if not parts.scheme or not parts.netloc:
        return url
    host = parts.hostname or ""
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        ascii_host = host
    netloc = ascii_host
    if parts.port:
        netloc = f"{ascii_host}:{parts.port}"
    encoded_path = quote(unquote(parts.path), safe="/:@!$&'()*+,;=-._~")
    encoded_query = quote(unquote(parts.query), safe="=&/:@!$'()*+,;?-._~")
    return urlunsplit((parts.scheme, netloc, encoded_path, encoded_query, ""))


def _fold_yo(text: str) -> str:
    return text.lower().replace("ё", "е")


def is_voronezh_relevant(
    title: str,
    summary: str = "",
    full_text: str = "",
    categories: list[str] | None = None,
    *,
    scope: str = "city",
    include_keywords: tuple[str, ...] = (),
    exclude_keywords: tuple[str, ...] = (),
    assume_voronezh: bool = False,
) -> bool:
    """Проверяет соответствие новости заданному охвату (city/region/all) и ключевым словам."""
    cats = " ".join(categories or [])
    combined = _fold_yo(f"{title}\n{summary}\n{cats}\n{full_text}")
    headline_and_lead = _fold_yo(f"{title}\n{summary}")

    for bad in exclude_keywords:
        if _fold_yo(bad) in combined:
            return False

    if include_keywords:
        if not any(_fold_yo(kw) in combined for kw in include_keywords):
            return False

    if scope == "all" or assume_voronezh:
        return True

    has_city_signal = any(pat.search(headline_and_lead) for pat in _CITY_EXPLICIT_PATTERNS) or bool(
        _CITY_ADJECTIVE_PATTERN.search(headline_and_lead)
    )
    if not has_city_signal and full_text:
        full_folded = _fold_yo(full_text)
        has_city_signal = any(pat.search(full_folded) for pat in _CITY_EXPLICIT_PATTERNS) or bool(
            _CITY_ADJECTIVE_PATTERN.search(full_folded)
        )

    has_region_signal = "воронеж" in combined or any(
        marker in combined for marker in _OBLAST_ONLY_MARKERS
    )

    if scope == "region":
        return has_city_signal or has_region_signal

    # scope == "city"
    if has_city_signal:
        return True
    return False


def is_national_relevant(
    title: str,
    summary: str = "",
    full_text: str = "",
    categories: list[str] | None = None,
    *,
    include_keywords: tuple[str, ...] = (),
    exclude_keywords: tuple[str, ...] = (),
) -> bool:
    """Отбирает общероссийские новости федерального значения (без спорта и локальных ЧП других регионов)."""
    cats_list = [cat for cat in (categories or []) if cat]
    cats_folded = _fold_yo(" ".join(cats_list))
    headline_and_lead = _fold_yo(f"{title}\n{summary}")
    combined = _fold_yo(f"{title}\n{summary}\n{cats_folded}\n{full_text}")

    for bad in exclude_keywords:
        if _fold_yo(bad) in combined:
            return False

    if include_keywords and not any(_fold_yo(kw) in combined for kw in include_keywords):
        return False

    for _, _, pattern in _IMPORTANCE_NEGATIVE_ANY_RULES:
        if pattern.search(combined):
            return False

    if "спорт" in cats_folded or "футбол" in cats_folded or "хоккей" in cats_folded:
        return False
    if _NATIONAL_REJECT_SPORTS_PATTERN.search(headline_and_lead):
        return False

    if "воронеж" in combined:
        return True

    if not _NATIONAL_ANCHOR_PATTERN.search(combined):
        return False

    title_folded = _fold_yo(title)
    if _OTHER_REGION_HEADLINE_PATTERN.search(title_folded) and not _NATIONAL_CITIZEN_IMPACT_PATTERN.search(
        headline_and_lead
    ):
        return False

    return True


_RU_INFLECTION_ENDINGS: tuple[str, ...] = (
    "иями", "ями", "ами", "ией", "ьем", "ием", "иям", "иях",
    "ого", "его", "ому", "ему", "ыми", "ими",
    "утся", "ются", "ались", "ились", "елись", "алась", "илась",
    "ится", "ется", "али", "или", "ели", "ала", "ила", "ела",
    "ая", "яя", "ое", "ее", "ые", "ие", "ый", "ий", "ой", "ых", "их", "ую", "юю",
    "ов", "ев", "ия", "ья", "ие", "ье", "ию", "ью", "ам", "ям", "ах", "ях",
    "ом", "ем", "ей", "ии", "ут", "ют", "ат", "ят", "ет", "ит", "ал", "ил", "ел",
    "ть", "ся", "сь", "а", "я", "о", "е", "у", "ю", "ы", "и", "ь",
)

_RE_DEDUP_LEFT_WITHOUT = re.compile(r"\b(?:остал\w*|остан\w*)\s+без\b")
_RE_DEDUP_LEADING_WITHOUT = re.compile(
    r"\bбез\s+(?=(?:холодн\w*\s+|горяч\w*\s+|питьев\w*\s+)?"
    r"(?:тепл\w*|отоплен\w*|вод\w*|свет\w*|газ\w*|электричеств\w*))"
)
_RE_DEDUP_DEPRIVED = re.compile(
    r"\bлишил\w*\b(?=\s+(?:холодн\w*\s+|горяч\w*\s+|питьев\w*\s+)?"
    r"(?:тепл\w*|отоплен\w*|вод\w*|свет\w*|газ\w*|электричеств\w*))"
)
_RE_DEDUP_HEAT_NOUN = re.compile(
    r"(\b(?:без|отключ\w*|подач\w*|огранич\w*|нет|верну\w*|восстанов\w*|возобнов\w*)"
    r"\b[^.!?\n]{0,35}?)\bтепл[аоуе]\b"
)
_RE_DEDUP_GVS = re.compile(r"\bгвс\b")
_RE_DEDUP_HVS = re.compile(r"\bхвс\b")
_RE_DEDUP_HEAT_SUPPLY = re.compile(r"\bтеплоснабжен\w*\b")
_RE_DEDUP_WATER_SUPPLY = re.compile(r"\bводоснабжен\w*\b")
_RE_DEDUP_THOUSAND = re.compile(r"\b(?:тысяч\w*|тыс\.?)")
_RE_DEDUP_RAIL = re.compile(r"\b(?:ржд|железнодорож\w*|поезд\w*)\b")
_NUMWORD_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bтре(?:х|мя|м)\b|\bтрет(?:ий|ья|ье|им|ьем|ьи)\b"), "3"),
    (re.compile(r"\bчетыр\w*\b|\bчетверт\w*\b"), "4"),
    (re.compile(r"\bпят(?:ь|и|ью|ер\w*|ый|ая|ое|ого|ому|ым|ом)\b"), "5"),
    (re.compile(r"\bшест(?:ь|и|ью|ер\w*|ой|ая|ое|ого|ому|ым|ом)\b"), "6"),
    (re.compile(r"\bсем(?:ь|и|ью|ер\w*)\b|\bседьм\w*\b"), "7"),
    (re.compile(r"\bвосем\w*\b|\bвосьм\w*\b"), "8"),
    (re.compile(r"\bдевят\w*\b"), "9"),
    (re.compile(r"\bдесят\w*\b"), "10"),
)
_RE_DEDUP_LOSS = re.compile(
    r"\b(?:уступ\w*|проигр\w*|потерпел\w*\s+поражен\w*|"
    r"не\s+удалось\s+(?:превзойт\w*|побед\w*|обыгра\w*|одол\w*))\b"
)
_RE_DEDUP_WIN = re.compile(r"\b(?:обыгр\w*|выигр\w*|разгром\w*)\b")
_RE_DEDUP_TRAFFIC_CTX = re.compile(r"\b(?:движен\w*|проезд\w*|парковк\w*|мост\w*|перекрест\w*)\b")
_RE_DEDUP_TRAFFIC_ACT = re.compile(
    r"\b(?:перекро\w*|перекрыт\w*|перекрыв\w*|закро\w*|закрыт\w*|запрет\w*|огранич\w*)\b"
)
_RE_DEDUP_FIRE = re.compile(r"\b(?:возгоран\w*|загорел\w*|горит|горят|вспыхнул\w*)\b")
_RE_DEDUP_DEATH = re.compile(r"\b(?:скончал\w*|умер\w*|погиб\w*|уш[её]л\s+из\s+жизни)\b")
_RE_DEDUP_ICE = re.compile(r"\b(?:льда|льду|льдом)\b")

_RE_CALENDAR_DATE = re.compile(
    r"\b(\d{1,2})\s+(январ\w*|феврал\w*|март\w*|апрел\w*|ма[йяею]|"
    r"июн\w*|июл\w*|август\w*|сентябр\w*|октябр\w*|ноябр\w*|декабр\w*)\b"
)
_RE_ROUTE_NUM = re.compile(
    r"(?:\b(?:маршрут\w*|автобус\w*|троллейбус\w*|трамва\w*)\s*(?:№\s*)?|№\s*)(\d{1,3})\b"
)
_RE_RESTORE_ACTION = re.compile(
    r"\b(?:вернул\w*|возобнов\w*|восстанов\w*|появил\w*\s+(?:вода|свет|тепло|отоплени\w*)|"
    r"дали\s+(?:тепло|воду|свет|отопление))\b"
)
_RE_OUTAGE_ACTION = re.compile(
    r"\b(?:отключ\w*|без\s+(?:холодн\w*\s+|горяч\w*\s+)?(?:воды|тепла|света|отопления|газа)|"
    r"остал\w*\s+без|остан\w*\s+без|прорыв\w*|порыв\w*|"
    r"огранич\w*[^.!?\n]{0,25}?(?:подач\w*|водоснабж\w*|теплоснабж\w*|отоплен\w*|вод\w*|тепл\w*)|"
    r"(?:подач\w*|водоснабж\w*|теплоснабж\w*|отоплен\w*|электроснабж\w*)[^.!?\n]{0,25}?огранич\w*)\b"
)
_RE_DISTRICT_NAME = re.compile(
    r"\b(коминтернов\w*|левобереж\w*|железнодорож\w*|ленинск\w*|советск\w*|центральн\w*)\s+район\w*"
    r"|\bв\s+(центре)\s+воронеж"
)
_RE_RESOURCE_WATER = re.compile(r"\b(?:вод[аеуы]|водоснабж\w*|хвс|гвс)\b")
_RE_RESOURCE_HEAT = re.compile(r"\b(?:отоплен\w*|теплоснабж\w*|тепл[аоуе]|батаре\w*)\b")
_RE_RESOURCE_POWER = re.compile(r"\b(?:свет[ау]?|электричеств\w*|электроэнерг\w*)\b")
_RE_RESOURCE_GAS = re.compile(r"\b(?:газ[ау]?|газоснабж\w*)\b")
_RE_PERSON_PAIR = re.compile(r"(?=(\b[А-ЯЁ][а-яё]{2,}\s+[А-ЯЁ][а-яё]{3,}\b))")
_RE_DEDUP_FEE = re.compile(r"\b(?:удержан\w*|комисси\w*)\b")
_NON_PERSON_STEMS = frozenset({
    "ворон", "росс", "госуд", "облас", "город", "район", "совет", "центр",
    "моско", "ленин", "почет", "заслу", "медиц", "наук", "докто", "профе",
    "униве", "извес", "минис", "федер", "едино", "прав", "алекс",
})
_RE_TRAFFIC_JAM = re.compile(r"\b(?:пробк\w*|затор\w*)\b")
_RE_TRAFFIC_JAM_CONTEXT = re.compile(r"\b(?:сков\w*|тянут\w*|балл\w*|утр\w*|вечер\w*|километр\w*|парализ\w*)\b")
_RE_DURATION_HOURS = re.compile(r"\b(\d{1,2})\s+час(?:а|ов)?\b")
_RE_STADIUM_TEAM = re.compile(
    r"\bстадион\w*\s+(?:«|\"|')?(?:факел|буран)\w*(?:»|\"|')?"
)
_RE_CLUB_BURAN = re.compile(r"\bбуран\w*\b")
_RE_CLUB_FAKEL = re.compile(r"\bфакел\w*\b")
_RE_ACCIDENT_ACTION = re.compile(r"\b(?:дтп|сбил\w*|врезал\w*|столкн\w*)\b")
_RE_WEEKEND_FORECAST_WORDS = re.compile(
    r"\b(?:погод\w*|синоптик\w*|мороз\w*|пасмур\w*|осадк\w*|снегопад\w*|потепле\w*|похолода\w*|"
    r"холодн\w*(?!\s+вод)|тепл\w*(?!\s+(?:трасс|сет|энерг|снабж|дом|кварт)))\b"
)
_RE_WEEKEND_WORD = re.compile(r"\bвыходн\w*\b")


def _ru_stem(word: str) -> str:
    stem = word
    if len(stem) >= 4 and "а" <= stem[0] <= "я":
        for suf in _RU_INFLECTION_ENDINGS:
            if stem.endswith(suf) and len(stem) - len(suf) >= 3:
                stem = stem[: -len(suf)]
                break
    return stem[:5] if len(stem) >= 5 else stem


def _normalize_dedup_phrases(folded: str) -> str:
    text = _RE_DEDUP_LEFT_WITHOUT.sub(" отключ ", folded)
    text = _RE_DEDUP_LEADING_WITHOUT.sub(" отключ ", text)
    text = _RE_DEDUP_DEPRIVED.sub(" отключ ", text)
    text = _RE_DEDUP_HEAT_NOUN.sub(r"\1 отопление", text)
    text = _RE_DEDUP_GVS.sub(" горячая вода ", text)
    text = _RE_DEDUP_HVS.sub(" холодная вода ", text)
    text = _RE_DEDUP_HEAT_SUPPLY.sub(" отопление ", text)
    text = _RE_DEDUP_WATER_SUPPLY.sub(" вода ", text)
    text = _RE_DEDUP_THOUSAND.sub(" тыс ", text)
    text = _RE_DEDUP_RAIL.sub(" ждпоезд ", text)
    for num_pat, num_val in _NUMWORD_REPLACEMENTS:
        text = num_pat.sub(f" {num_val} ", text)
    text = _RE_DEDUP_LOSS.sub(" проиграл ", text)
    text = _RE_DEDUP_WIN.sub(" победа ", text)
    if _RE_DEDUP_TRAFFIC_CTX.search(text):
        text = _RE_DEDUP_TRAFFIC_ACT.sub(" перекры ", text)
    text = _RE_DEDUP_FIRE.sub(" пожар ", text)
    text = _RE_DEDUP_DEATH.sub(" погиб ", text)
    text = _RE_DEDUP_ICE.sub(" лед ", text)
    text = _RE_DEDUP_FEE.sub(" сбор ", text)
    return text


def tokenize_for_dedup(title: str) -> set[str]:
    """Извлекает нормализованные основы значимых слов и синонимов для поиска дублей."""
    folded = _normalize_dedup_phrases(_fold_yo(title))
    tokens: set[str] = set()
    for word in _RE_WORD.findall(folded):
        if word.isdigit():
            if len(word) >= 2 or word in {"3", "4", "5", "6", "7", "8", "9"}:
                tokens.add(word)
            continue
        if len(word) < 3 or word in _DEDUP_STOPWORDS:
            continue
        if word.startswith("воронеж") and len(word) <= 13:
            continue
        tokens.add(_ru_stem(word))
    return tokens


def _extract_calendar_dates(folded_text: str) -> set[tuple[str, str]]:
    return {(m.group(1).lstrip("0") or "0", m.group(2)[:3]) for m in _RE_CALENDAR_DATE.finditer(folded_text)}


def _extract_route_numbers(folded_text: str) -> set[str]:
    return {m.group(1) for m in _RE_ROUTE_NUM.finditer(folded_text)}


def _has_conflicting_anchors(title_a: str, title_b: str) -> bool:
    """Возвращает True, если заголовки явно относятся к разным датам, маршрутам, улицам или фазе аварии."""
    norm_a = _fold_yo(title_a)
    norm_b = _fold_yo(title_b)

    dates_a = _extract_calendar_dates(norm_a)
    dates_b = _extract_calendar_dates(norm_b)
    if dates_a and dates_b and dates_a.isdisjoint(dates_b):
        return True

    routes_a = _extract_route_numbers(norm_a)
    routes_b = _extract_route_numbers(norm_b)
    if routes_a and routes_b and routes_a.isdisjoint(routes_b):
        return True

    streets_a = _street_name_keys(title_a)
    streets_b = _street_name_keys(title_b)
    if streets_a and streets_b and streets_a.isdisjoint(streets_b):
        return True

    restore_a = bool(_RE_RESTORE_ACTION.search(norm_a))
    restore_b = bool(_RE_RESTORE_ACTION.search(norm_b))
    outage_a = bool(_RE_OUTAGE_ACTION.search(norm_a)) and not restore_a
    outage_b = bool(_RE_OUTAGE_ACTION.search(norm_b)) and not restore_b
    if (restore_a and outage_b) or (restore_b and outage_a):
        return True

    return False


def _within_hours(time_a: datetime | None, time_b: datetime | None, max_hours: float) -> bool:
    if time_a is None or time_b is None:
        return True
    dt_a = time_a if time_a.tzinfo is not None else time_a.replace(tzinfo=timezone.utc)
    dt_b = time_b if time_b.tzinfo is not None else time_b.replace(tzinfo=timezone.utc)
    return abs((dt_a - dt_b).total_seconds()) <= max_hours * 3600.0


def _dedup_lead(summary: str, full_text: str = "", max_chars: int = 700) -> str:
    sum_part = summary.strip()
    full_part = full_text.strip()
    if sum_part and full_part and full_part != sum_part and full_part not in sum_part:
        raw = f"{sum_part}\n{full_part}"
    else:
        raw = sum_part or full_part
    if not raw:
        return ""
    return clean_media_boilerplate(raw)[:max_chars]


def _same_sports_match(
    text_a: str,
    text_b: str,
    *,
    time_a: datetime | None,
    time_b: datetime | None,
) -> bool:
    if not _within_hours(time_a, time_b, 36.0):
        return False

    def _club_and_outcome(raw: str) -> tuple[set[str], set[str]]:
        folded = _RE_STADIUM_TEAM.sub(" ", _fold_yo(raw))
        clubs: set[str] = set()
        if _RE_CLUB_BURAN.search(folded):
            clubs.add("буран")
        if _RE_CLUB_FAKEL.search(folded):
            clubs.add("факел")
        if not clubs:
            return clubs, set()
        outcomes: set[str] = set()
        if _RE_DEDUP_LOSS.search(folded):
            outcomes.add("loss")
        if _RE_DEDUP_WIN.search(folded) or re.search(r"\bпобед\w*\b", folded):
            outcomes.add("win")
        if re.search(r"\b(?:вничь\w*|ничь\w*)\b", folded):
            outcomes.add("draw")
        return clubs, outcomes

    clubs_a, out_a = _club_and_outcome(text_a)
    clubs_b, out_b = _club_and_outcome(text_b)
    return bool(clubs_a & clubs_b) and bool(out_a) and out_a == out_b


def _event_categories(text: str) -> set[str]:
    folded = _fold_yo(text)
    cats: set[str] = set()
    if _RE_OUTAGE_ACTION.search(folded):
        cats.add("outage")
    if _RE_DEDUP_TRAFFIC_CTX.search(folded) and _RE_DEDUP_TRAFFIC_ACT.search(folded):
        cats.add("closure")
    if _RE_DEDUP_FIRE.search(folded) or "пожар" in folded:
        cats.add("fire")
    if _RE_ACCIDENT_ACTION.search(folded):
        cats.add("accident")
    return cats


def titles_are_similar(
    title_a: str,
    title_b: str,
    threshold: float = 0.62,
) -> bool:
    """Определяет, описывают ли два заголовка одно и то же событие."""
    if threshold >= 1.0:
        return False
    norm_a = _fold_yo(title_a).strip()
    norm_b = _fold_yo(title_b).strip()
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True

    if _has_conflicting_anchors(title_a, title_b):
        return False

    tokens_a = tokenize_for_dedup(norm_a)
    tokens_b = tokenize_for_dedup(norm_b)
    if tokens_a and tokens_b:
        intersection = len(tokens_a & tokens_b)
        union = len(tokens_a | tokens_b)
        jaccard = intersection / union
        overlap = intersection / min(len(tokens_a), len(tokens_b))
        if jaccard >= threshold:
            return True
        if min(len(tokens_a), len(tokens_b)) >= 3 and overlap >= max(threshold + 0.10, 0.72):
            return True

    seq_ratio = SequenceMatcher(None, norm_a, norm_b).ratio()
    if not tokens_a or not tokens_b:
        return seq_ratio >= max(threshold + 0.16, 0.80)
    return seq_ratio >= 0.92


def _same_landmark_closure(body_a: str, body_b: str, *, time_a: datetime | None, time_b: datetime | None) -> bool:
    if not _within_hours(time_a, time_b, 36.0):
        return False
    cats_a = _event_categories(body_a)
    cats_b = _event_categories(body_b)
    if "closure" not in cats_a or "closure" not in cats_b:
        return False
    folded_a = _fold_yo(body_a)
    folded_b = _fold_yo(body_b)
    return bool(_RE_CLUB_FAKEL.search(folded_a) and _RE_CLUB_FAKEL.search(folded_b))


def _same_weekend_forecast(
    title_a: str,
    title_b: str,
    tokens_ta: set[str],
    tokens_tb: set[str],
    *,
    time_a: datetime | None,
    time_b: datetime | None,
) -> bool:
    if not _within_hours(time_a, time_b, 36.0):
        return False
    folded_a = _fold_yo(title_a)
    folded_b = _fold_yo(title_b)
    if not (_RE_WEEKEND_WORD.search(folded_a) and _RE_WEEKEND_WORD.search(folded_b)):
        return False
    if not (_RE_WEEKEND_FORECAST_WORDS.search(folded_a) and _RE_WEEKEND_FORECAST_WORDS.search(folded_b)):
        return False
    return len(tokens_ta & tokens_tb) >= 2


def _extract_districts(folded_text: str) -> set[str]:
    found: set[str] = set()
    for m in _RE_DISTRICT_NAME.finditer(folded_text):
        raw = (m.group(1) or m.group(2) or "").strip()
        if raw:
            found.add(raw[:5])
    return found


def _extract_person_pairs(raw_text: str) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for m in _RE_PERSON_PAIR.finditer(raw_text):
        w1, w2 = m.group(1).split(None, 1)
        s1 = _ru_stem(_fold_yo(w1))
        s2 = _ru_stem(_fold_yo(w2))
        if s1 in _NON_PERSON_STEMS or s2 in _NON_PERSON_STEMS:
            continue
        pairs.add((s1, s2))
    return pairs


def _conflicting_body_anchors(body_a: str, body_b: str) -> bool:
    """Возвращает True, если тела новостей явно говорят о разных районах, людях или длительности."""
    folded_a = _fold_yo(body_a)
    folded_b = _fold_yo(body_b)

    dist_a = _extract_districts(folded_a)
    dist_b = _extract_districts(folded_b)
    if dist_a and dist_b and dist_a.isdisjoint(dist_b):
        return True

    if _RE_DEDUP_DEATH.search(folded_a) and _RE_DEDUP_DEATH.search(folded_b):
        p_a = _extract_person_pairs(body_a)
        p_b = _extract_person_pairs(body_b)
        if p_a and p_b and p_a.isdisjoint(p_b):
            return True

    norm_a = _normalize_dedup_phrases(folded_a)
    norm_b = _normalize_dedup_phrases(folded_b)
    hrs_a = {m.group(1) for m in _RE_DURATION_HOURS.finditer(norm_a)}
    hrs_b = {m.group(1) for m in _RE_DURATION_HOURS.finditer(norm_b)}
    if hrs_a and hrs_b and hrs_a.isdisjoint(hrs_b):
        return True

    return False


def _same_district_outage(
    body_a: str,
    body_b: str,
    *,
    time_a: datetime | None,
    time_b: datetime | None,
) -> bool:
    if not _within_hours(time_a, time_b, 36.0):
        return False
    folded_a = _fold_yo(body_a)
    folded_b = _fold_yo(body_b)
    if not (_RE_OUTAGE_ACTION.search(folded_a) and _RE_OUTAGE_ACTION.search(folded_b)):
        return False

    def _resources(txt: str) -> set[str]:
        res: set[str] = set()
        if _RE_RESOURCE_WATER.search(txt):
            res.add("water")
        if _RE_RESOURCE_HEAT.search(txt):
            res.add("heat")
        if _RE_RESOURCE_POWER.search(txt):
            res.add("power")
        if _RE_RESOURCE_GAS.search(txt):
            res.add("gas")
        return res

    dist_a = _extract_districts(folded_a)
    dist_b = _extract_districts(folded_b)
    if not (dist_a & dist_b):
        return False
    return bool(_resources(folded_a) & _resources(folded_b))


def _same_person_death(
    body_a: str,
    body_b: str,
    *,
    time_a: datetime | None,
    time_b: datetime | None,
) -> bool:
    if not _within_hours(time_a, time_b, 72.0):
        return False
    folded_a = _fold_yo(body_a)
    folded_b = _fold_yo(body_b)
    if not (_RE_DEDUP_DEATH.search(folded_a) and _RE_DEDUP_DEATH.search(folded_b)):
        return False
    return bool(_extract_person_pairs(body_a) & _extract_person_pairs(body_b))


def _same_traffic_jam(
    body_a: str,
    body_b: str,
    *,
    time_a: datetime | None,
    time_b: datetime | None,
) -> bool:
    if not _within_hours(time_a, time_b, 12.0):
        return False
    folded_a = _fold_yo(body_a)
    folded_b = _fold_yo(body_b)
    return bool(
        _RE_TRAFFIC_JAM.search(folded_a)
        and _RE_TRAFFIC_JAM.search(folded_b)
        and _RE_TRAFFIC_JAM_CONTEXT.search(folded_a)
        and _RE_TRAFFIC_JAM_CONTEXT.search(folded_b)
    )


def items_are_similar(
    title_a: str,
    summary_a: str = "",
    title_b: str = "",
    summary_b: str = "",
    *,
    full_text_a: str = "",
    full_text_b: str = "",
    threshold: float = 0.62,
    time_a: datetime | None = None,
    time_b: datetime | None = None,
) -> bool:
    """Многоуровневая проверка дублирования двух новостей по заголовкам, анонсам и ключевым деталям."""
    if threshold >= 1.0:
        return False

    lead_a = _dedup_lead(summary_a, full_text_a, max_chars=700)
    lead_b = _dedup_lead(summary_b, full_text_b, max_chars=700)
    body_a = f"{title_a}\n{lead_a}".strip()
    body_b = f"{title_b}\n{lead_b}".strip()

    if _has_conflicting_anchors(title_a, title_b) or _conflicting_body_anchors(body_a, body_b):
        return False
    if titles_are_similar(title_a, title_b, threshold=threshold):
        return True

    if _same_sports_match(body_a, body_b, time_a=time_a, time_b=time_b):
        return True
    if _same_landmark_closure(body_a, body_b, time_a=time_a, time_b=time_b):
        return True

    tokens_ta = tokenize_for_dedup(title_a)
    tokens_tb = tokenize_for_dedup(title_b)
    if _same_weekend_forecast(title_a, title_b, tokens_ta, tokens_tb, time_a=time_a, time_b=time_b):
        return True
    if _same_person_death(body_a, body_b, time_a=time_a, time_b=time_b):
        return True
    if _same_traffic_jam(body_a, body_b, time_a=time_a, time_b=time_b):
        return True

    streets_a = _street_name_keys(body_a)
    streets_b = _street_name_keys(body_b)
    shared_streets = bool(streets_a & streets_b)
    shared_cats = _event_categories(body_a) & _event_categories(body_b)
    if shared_streets and _within_hours(time_a, time_b, 36.0) and shared_cats:
        return True
    if streets_a and streets_b and not shared_streets:
        return False

    if _same_district_outage(body_a, body_b, time_a=time_a, time_b=time_b):
        return True

    if not lead_a and not lead_b:
        return False

    tokens_la = tokenize_for_dedup(body_a)
    tokens_lb = tokenize_for_dedup(body_b)
    title_shared = len(tokens_ta & tokens_tb)
    has_generic_title = min(len(tokens_ta), len(tokens_tb)) <= 3 and bool(shared_cats)
    anchor_ok = title_shared >= 1 or shared_streets or has_generic_title

    cover_ratio = max(threshold + 0.13, 0.75)
    if tokens_ta and tokens_lb and len(tokens_ta) >= 3 and (title_shared >= 1 or shared_streets):
        if (len(tokens_ta & tokens_lb) / len(tokens_ta)) >= cover_ratio:
            return True
    if tokens_tb and tokens_la and len(tokens_tb) >= 3 and (title_shared >= 1 or shared_streets):
        if (len(tokens_tb & tokens_la) / len(tokens_tb)) >= cover_ratio:
            return True

    if len(tokens_la) >= 5 and len(tokens_lb) >= 5 and anchor_ok:
        inter = len(tokens_la & tokens_lb)
        if inter >= 4:
            jaccard = inter / len(tokens_la | tokens_lb)
            overlap = inter / min(len(tokens_la), len(tokens_lb))
            if jaccard >= max(threshold - 0.14, 0.46) or overlap >= max(threshold + 0.04, 0.66):
                return True

    return False


def _match_topic(
    categories: list[str],
    title: str,
    summary: str = "",
    *,
    item_scope: str = "local",
) -> tuple[str, str]:
    primary = _fold_yo(" ".join(categories) + " " + title)
    for keywords, emoji, label in _TOPIC_RULES:
        if any(kw in primary for kw in keywords):
            return emoji, label
    if summary:
        secondary = _fold_yo(summary)
        for keywords, emoji, label in _TOPIC_RULES:
            if any(kw in secondary for kw in keywords):
                return emoji, label
    return ("📰", "Россия") if item_scope == "national" else ("📰", "Город")


def _pick_emoji(
    categories: list[str],
    title: str,
    summary: str = "",
    *,
    item_scope: str = "local",
) -> str:
    return _match_topic(categories, title, summary, item_scope=item_scope)[0]


def pick_news_topic_label(
    categories: list[str],
    title: str,
    summary: str = "",
    *,
    item_scope: str = "local",
) -> str:
    """Возвращает короткое название темы новости для карточки/хэштега."""
    return _match_topic(categories, title, summary, item_scope=item_scope)[1]


def build_hashtags(
    categories: list[str],
    default_tag: str = "Воронеж",
    *,
    title: str = "",
    summary: str = "",
    item_scope: str = "local",
) -> list[str]:
    """Формирует список до 3 аккуратных хэштегов без пробелов и спецсимволов."""
    tags: list[str] = []
    seen: set[str] = set()

    def _add(raw_tag: str) -> None:
        cleaned = re.sub(r"[^0-9A-Za-zА-Яа-яЁё_]+", "_", raw_tag.strip()).strip("_")
        if not cleaned or len(cleaned) > 28:
            return
        key = _fold_yo(cleaned)
        if key in seen:
            return
        seen.add(key)
        tags.append(f"#{cleaned}")

    is_national = item_scope == "national" or _fold_yo(default_tag) == "россия"
    if is_national:
        _add("Россия")
        if "воронеж" in _fold_yo(f"{title}\n{summary}"):
            _add("Воронеж")
    else:
        _add("Воронеж")
    if default_tag:
        _add(default_tag)
    for cat in categories:
        if len(tags) >= 3:
            break
        if is_national and _fold_yo(cat.strip()) in {"лента новостей", "картина дня"}:
            continue
        _add(cat)
    if len(tags) < 2 and (title or summary):
        _add(pick_news_topic_label(categories, title, summary, item_scope=item_scope))
    return tags[:3]


_URGENT_PATTERN = re.compile(
    r"\b(?:эвакуац\w*|пожар\w*|взрыв\w*|обруш\w*)\b|"
    r"без\s+(?:холодн\w*\s+|горяч\w*\s+|питьев\w*\s+)?(?:отоплен\w*|воды|света|тепла|газа|электричеств\w*)|"
    r"(?:холодн\w*\s+|горяч\w*\s+)?(?:отоплен\w*|вод\w*|свет\w*|тепл\w*|газ\w*|гвс)"
    r"(?:\s+и\s+(?:отоплен\w*|вод\w*|свет\w*|тепл\w*))?\s+отключ\w*|"
    r"отключ\w*\s+(?:холодн\w*\s+|горяч\w*\s+)?(?:отоплен\w*|вод\w*|свет\w*|тепл\w*|газ\w*|гвс)|"
    r"ограничен\w*\s+(?:подачи\s+)?(?:холодн\w*\s+|горяч\w*\s+)?(?:водоснабж\w*|теплоснабж\w*|вод\w*)|"
    r"коммунальн\w*\s+авари\w*|прорыв\w*\s+труб|"
    r"\bперекроют\s+движен|\bперекрыти\w*\s+движен|закроют\s+проезд|отмен\w*\s+электрич\w*|"
    r"пропа\w+\s+без\s+вести|поиски\s+пропав"
)

_LOCATION_EVENT_PATTERN = re.compile(
    r"отключ\w*|без\s+(?:отоплен\w*|воды|света|тепла|газа|электричеств\w*)|"
    r"огранич\w*\s+(?:подач\w*|водоснабж\w*|теплоснабж\w*|движен\w*|проезд\w*)|"
    r"перекро\w*|перекрыт\w*|закроют\s+проезд|светофор\w*|"
    r"порыв\w*|прорыв\w*|утечк\w*|ремонт\w*\s+(?:дорог\w*|теплотрасс\w*|сет\w*|труб\w*)|"
    r"водоканал\w*|рвк-воронеж|рир\s+энерго|квадр\w*|котельн\w*|"
    r"авари\w*\s+(?:на\s+)?(?:сет\w*|теплосет\w*|водопровод\w*|труб\w*)|"
    r"\b(?:дтп|пожар\w*|возгорание|эвакуац\w*)\b"
)

_STREET_PREFIX = (
    r"(?:ул\.?|улиц[аеуы]?|пр-?т\.?|пр\.|проспект[аеу]?|"
    r"пер\.?|переул(?:ок|ка|ке|ку|ком)?|бул\.?|б-р|бульвар[аеу]?|"
    r"проезд[аеу]?|наб\.?|набережн(?:ая|ой|ую)|пл\.?|площад[иь]|"
    r"мкр\.?|микрорайон[аеу]?|квартал[аеу]?|шоссе)"
)

_SPECIFIC_STREET_RE = re.compile(
    rf"(?i:{_STREET_PREFIX})\s+(?:\d+(?:-[а-яё]+)?\s+)?(?P<name1>[А-ЯЁ][А-ЯЁа-яё0-9\-]{{1,}})"
    r"|(?P<name2>[А-ЯЁ][а-яё\-]{2,}(?:\s+[А-ЯЁ][а-яё\-]{2,})?)\s+"
    r"(?i:проспект[аеу]?|бульвар[аеу]?|переул(?:ок|ка|ке|ку)?|шоссе|"
    r"набережн(?:ая|ой|ую)|мост[аеу]?|путепровод[аеу]?|площад[иь])"
    r"|(?i:по\s+адрес[ау]м?\s*:|список\s+(?:адресов|домов|улиц)\s*:)"
)

_RE_HOUSE_NUMBERS = re.compile(
    r"(?:д\.|дома?\s*№?)\s*\d+|(?:ул\.?|улиц[аеуы]?|проспект[аеу]?|пр-?т|пер\.?|бул\.?)\s+[^.!?\n]{2,40},\s*\d+"
)
_RE_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+(?=[А-ЯЁA-Z0-9«\"•—\-])")
_NON_BREAKING_ABBREVS = frozenset({
    "ул", "пр", "пр-т", "пер", "бул", "б-р", "наб", "пл", "д", "к", "корп",
    "стр", "мкр", "кв", "оф", "г", "обл", "р-н", "им", "см", "др", "ст", "ш",
})
_RE_TRAILING_ABBREV = re.compile(r"([A-Za-zА-Яа-яЁё\-]+)\.$")


def _split_sentences(text: str) -> list[str]:
    """Делит текст на предложения, не разрывая сокращения вроде ул., пер., д., мкр."""
    parts: list[str] = []
    start = 0
    for m in _RE_SENTENCE_BOUNDARY.finditer(text):
        before = text[start:m.start()]
        abbr_m = _RE_TRAILING_ABBREV.search(before)
        if abbr_m:
            token = _fold_yo(abbr_m.group(1))
            if token in _NON_BREAKING_ABBREVS or len(token) == 1:
                continue
        piece = text[start:m.start()].strip()
        if piece:
            parts.append(piece)
        start = m.end()
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


_RE_ADDRESS_LEAD = re.compile(
    r"^.*?\b(?P<lead>(?:по\s+(?:следующим\s+)?адресам|по\s+адресу|список\s+(?:адресов|домов|улиц)|"
    r"под\s+ограничение\s+попал[иао]?|ограничат\s+по\s+адресам|отключат\s+по\s+адресам)\s*:\s*)",
    re.IGNORECASE,
)

_MEDIA_OUTLET_NAMES = (
    r"(?:"
    r"\bриа\s*[«\"']?\s*воронеж\s*[»\"']?|"
    r"\bриа\s+новост(?:и|ям|ей)\b|"
    r"\bмо[её]!(?:\s*(?:online|онлайн))?|"
    r"\bвести\s*[«\"']?\s*воронеж\s*[»\"']?|"
    r"\bгорком\s*36\b|\bгтрк\s*[«\"']?\s*воронеж\s*[»\"']?|"
    r"\b(?:tv|тв)\s*[«\"']?\s*губерния\s*[»\"']?|"
    r"\bабирег\w*\b|\bкоммун[аеы]\b|"
    r"\bблокнот\s*[«\"']?\s*воронеж\s*[»\"']?|"
    r"\bворонежград\b|"
    r"\b(?:тасс|tass|интерфакс\w*|interfax\.ru|рбк|rbc)\b|"
    r"\bроссийск(?:ая|ой)\s+газет[аеы]\b|\brg\.ru\b|\blenta\.ru\b|\bлент[аы]\.ру\b"
    r")"
)

_SOCIAL_PLATFORMS_RE = re.compile(
    r"(?:"
    r"https?://(?:t\.me|telegram\.me|vk\.com|vk\.ru|max\.ru|dzen\.ru|zen\.yandex\.ru|ok\.ru|rutube\.ru)/\S+|"
    r"\bt\.me/\S+|"
    r"@[A-Za-z0-9_]{4,}"
    r")",
    re.IGNORECASE,
)

_SOCIAL_PROMO_SENTENCE_RE = re.compile(
    r"(?:"
    r"подпис\w*\s+на\s+(?:наш|канал|страниц|телеграм|telegram|вк|vk|дзен|max|макс|соцсет)|"
    r"больше\s+(?:новост\w*|подробност\w*|интересно\w*)\s+(?:в|на)\s+"
    r"(?:наш|телеграм|telegram|вк|vk|дзен|max|макс|соцсет|канал)|"
    r"следите\s+за\s+(?:новост\w*|нами|обновлен\w*)\s+(?:в|на)|"
    r"присоединяйтесь\s+к\s+нам|"
    r"наш(?:и|их|ем|ему)?\s+(?:соцсет\w*|телеграм\w*-?канал\w*|telegram\w*-?канал\w*|"
    r"дзен\w*|канал\w*\s+(?:в|на)\s+(?:telegram|телеграм|вк|vk|дзен|max|макс))|"
    r"читай(?:те)?\s+(?:нас|" + _MEDIA_OUTLET_NAMES + r")\s+(?:в|на)\s+"
    r"(?:telegram|телеграм|вк|vk|дзен|ок|ok|max|макс|соцсет)|"
    r"(?:telegram|телеграм)\s*,\s*(?:вконтакте|vk)(?:\s*(?:,|\s+и)\s*(?:одноклассник\w*|ок|дзен\w*|max|макс))+|"
    r"войдите,\s*чтобы\s+добавить\s+в\s+закладки|"
    r"для\s+просмотра\s+видео\s+включите\s+поддержку\s+javascript|поддерживает\s+html5\s+видео"
    r")",
    re.IGNORECASE,
)

_MEDIA_DATELINE_RE = re.compile(
    r"^(?:"
    r"[А-ЯЁA-Z][А-ЯЁA-Zа-яё\s\-]{1,30},\s+\d{1,2}\s+[а-яё]+\.?\s*[—–-]\s*(?:РИА\s+Новости|ТАСС|Интерфакс)\.?|"
    r"[А-ЯЁA-Z][А-ЯЁа-яё\s\-]{1,30}\.\s+\d{1,2}\s+[а-яё]+\.?\s*[—–-]?\s*(?:INTERFAX\.RU|ИНТЕРФАКС|ТАСС)\s*[—–-]?"
    r")\s*",
    re.IGNORECASE,
)

_MEDIA_ATTRIBUTION_INLINE_RE = re.compile(
    r"\s*(?:"
    r"(?:корреспондент(?:у|ам|ом|ы)?|журналист(?:у|ам|ами|ы)?|редакци(?:и|ю|ей))\s+"
    + _MEDIA_OUTLET_NAMES
    + r"|"
    r"(?:об\s+этом\s+)?(?:корреспонденту|журналисту)\s+(?:издания|портала|телеканала|газеты)\b"
    r")\s*",
    re.IGNORECASE,
)

_BOILERPLATE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:подробност[ией]*|подробнее)\s*(?:—|-|:)?\s*(?:читайте|смотрите|узнайте|в\s+материале|на\s+сайте).*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"читайте\s+(?:также|подробнее|в\s+нашем|в\s+телеграм|в\s+telegram|на\s+сайте).*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:войдите,\s*чтобы\s+добавить\s+в\s+закладки\s*)?"
        r"читай(?:те)?\s+(?:нас\s+|" + _MEDIA_OUTLET_NAMES + r"\s+)?в\s+"
        r"(?:max|макс|дзен|vk|вк|ок|ok|telegram|телеграм)"
        r"(?:\s*[,|/и]?\s*(?:max|макс|дзен|vk|вк|ок|ok|telegram|телеграм))*\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:войдите,\s*чтобы\s+добавить\s+в\s+закладки|добавьте\s+в\s+закладки)\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"для\s+просмотра\s+видео\s+включите\s+поддержку\s+javascript[^.!?\n]*?(?:html5\s+видео\.?\s*|$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"подписывай(?:тесь|ся)\s+на\s+(?:наш|" + _MEDIA_OUTLET_NAMES + r").*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:(?:как|об\s+этом)\s+(?:ранее\s+)?|(?:ранее\s+)?)"
        r"(?:сообщал[аио]?|рассказал[аио]?|переда[её]т|пишет|писал[аио]?)\s+"
        r"(?:" + _MEDIA_OUTLET_NAMES + r"|(?:корреспондент|портал|издание|телеканал)\b[^,.!?]*)[,.!?]?\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:ранее\s+)?"
        + _MEDIA_OUTLET_NAMES
        + r"\s+(?:уже\s+)?(?:писал[аои]?|сообщал[аои]?|рассказывал[аои]?|"
        r"передавал[аои]?|отмечал[аои]?)\s*(?:,\s*что\b|:)\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\s*(?:фото|видео|источник)\s*:\s*(?:соцсети|архив|предоставлено|читател\w*|"
        + _MEDIA_OUTLET_NAMES
        + r")?[^.!?\n]*$",
        re.IGNORECASE,
    ),
    re.compile(r"\s*(?:подпишись|следите\s+за\s+новостями|больше\s+новостей)\b[^.!?\n]*$", re.IGNORECASE),
    re.compile(r"(?:\s+#[A-Za-zА-Яа-яЁё0-9_]+){2,}\s*$"),
    re.compile(r"\s*\b(?:12|16|18)\+\s*$"),
)

_LEAD_WATER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^[🛠⚠❗⚡🔥📢💬📌👉🔹🔸📍✅⛔🚨\uFE0F\s]+"),
    _MEDIA_DATELINE_RE,
    re.compile(
        r"^(?:Уважаем(?:ые|ый|ая)\s+"
        r"(?:воронежцы|жители(?:\s+Воронежа|\s+области|\s+региона)?|горожане|"
        r"абоненты|пассажиры|водители|автовладельцы|родители|друзья)|"
        r"Дорогие\s+(?:воронежцы|земляки|друзья)|Друзья)[!,.:\s]+",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:Внимание[!,.:\s]+|Вниманию\s+(?:жителей|воронежцев|пассажиров|водителей)[!,.:\s]+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:(?:В\s+)?пресс-?служб[аеы]\s+[^,.!?:]{2,55}|"
        r"(?:В\s+)?(?:мэрии|администрации)\s+(?:Воронежа|города)|"
        r"(?:ГУ\s+)?МЧС(?:\s+России)?\s+по\s+Воронежской\s+области|"
        r"(?:ГУ\s+)?МВД(?:\s+России)?\s+по\s+Воронежской\s+области|"
        r"(?:Госавтоинспекция|ГИБДД|Прокуратура|Следственный\s+комитет|СК)\s+[^,.!?:]{0,45})"
        r"\s+(?:сообщает|сообщил[аи]?|информирует|напоминает|предупреждает|"
        r"рассказал[аи]?|уточняет|уточнил[аи]?|отметил[аи]?|заявил[аи]?)"
        r"\s*(?:,\s*что\b|:)\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:Сообщаем|Информируем|Напоминаем|Доводим\s+до\s+сведения|Стало\s+известно)\s*,\s*что\s+",
        re.IGNORECASE,
    ),
    re.compile(
        r"^По\s+(?:информации|данным|сведениям)\s+"
        r"(?:пресс-?службы\s+[^,.!?:]{2,45}|ведомства|администрации\s+(?:города|Воронежа)|источника)"
        r"\s*[,:]\s*",
        re.IGNORECASE,
    ),
)

_TITLE_MEDIA_SUFFIX_RE = re.compile(
    r"\s*(?:[\[(](?:фото|видео|обновлено|эксклюзив)[\])]|"
    r"[—–-]\s*(?:новости\s+воронежа[^—–-]*[—–-]\s*)?"
    + _MEDIA_OUTLET_NAMES
    + r")\s*$",
    re.IGNORECASE,
)


def _strip_lead_water(text: str, *, min_remaining: int = 18) -> str:
    current = text.strip()
    for _ in range(3):
        changed = False
        for pat in _LEAD_WATER_PATTERNS:
            m = pat.match(current)
            if not m:
                continue
            tail = current[m.end():].strip(" ,—–-•")
            if len(tail) >= min_remaining:
                current = tail
                changed = True
                break
        if not changed:
            break
    return current


def clean_editorial_title(title: str, *, max_len: int = 145) -> str:
    """Очищает заголовок от канцелярита пресс-релизов, лишних эмодзи и хвостов СМИ."""
    cleaned = re.sub(r"\s+", " ", (title or "").strip())
    if not cleaned:
        return ""
    cleaned = _SOCIAL_PLATFORMS_RE.sub("", cleaned)
    cleaned = _TITLE_MEDIA_SUFFIX_RE.sub("", cleaned).strip()
    cleaned = _MEDIA_ATTRIBUTION_INLINE_RE.sub(" ", cleaned)
    cleaned = _strip_lead_water(cleaned, min_remaining=18)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,—-•")
    if cleaned and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    if len(cleaned) > max_len:
        cleaned = truncate_text(cleaned, max_len)
    return cleaned


def clean_media_boilerplate(text: str) -> str:
    """Вырезает упоминания других изданий, их соцсетей, промо-призывы и канцелярит."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    cleaned = _SOCIAL_PLATFORMS_RE.sub("", cleaned)
    cleaned = _strip_lead_water(cleaned, min_remaining=18)
    for pat in _BOILERPLATE_PATTERNS:
        candidate = pat.sub("", cleaned).strip()
        if candidate or pat in _BOILERPLATE_PATTERNS[:5]:
            cleaned = candidate
    cleaned = _MEDIA_ATTRIBUTION_INLINE_RE.sub(" ", cleaned)
    if cleaned:
        kept_sentences = [
            sent.strip()
            for sent in _split_sentences(_normalize_sentence_spacing(cleaned))
            if sent.strip() and not _SOCIAL_PROMO_SENTENCE_RE.search(sent)
        ]
        cleaned = " ".join(kept_sentences) if kept_sentences else ""
    cleaned = _strip_lead_water(cleaned, min_remaining=18)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,—–-•")
    if cleaned and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    return cleaned


def is_urgent_news(title: str, summary: str = "") -> bool:
    """Определяет критически важные городские новости для пометки ⚡️ СРОЧНО."""
    folded = _fold_yo(f"{title}\n{summary}")
    return bool(_URGENT_PATTERN.search(folded))


def is_location_sensitive_event(title: str, summary: str = "") -> bool:
    """Возвращает True для новостей об отключениях, перекрытиях, авариях и ЧП, где важны адреса."""
    folded = _fold_yo(f"{title}\n{summary}")
    return bool(_LOCATION_EVENT_PATTERN.search(folded))


def has_street_details(text: str) -> bool:
    """Проверяет, есть ли в тексте конкретные названия улиц, проспектов, мостов или списки адресов."""
    return bool(text and _SPECIFIC_STREET_RE.search(text))


def _street_name_keys(text: str) -> set[str]:
    keys: set[str] = set()
    for m in _SPECIFIC_STREET_RE.finditer(text):
        raw_name = (m.group("name1") or m.group("name2") or "").strip()
        if not raw_name:
            continue
        folded = _fold_yo(raw_name)
        keys.add(folded[:5] if len(folded) >= 5 else folded)
    return keys


def _trim_address_intro(chunk: str, max_len: int | None) -> str:
    if max_len is None or len(chunk) <= max_len:
        return chunk
    lead_m = _RE_ADDRESS_LEAD.match(chunk)
    if lead_m:
        tail = chunk[lead_m.end():].strip()
        if tail and has_street_details(tail):
            return tail
    return chunk


_RE_ADDR_TOKENS = re.compile(r"\d+[а-яёa-z]?(?:/\d+[а-яёa-z]?)?", re.IGNORECASE)


def extract_street_snippet(
    text: str,
    *,
    title: str = "",
    exclude_seen_text: str = "",
    max_len: int | None = 260,
) -> str:
    """Извлекает из текста конкретные улицы и адреса, которых ещё нет в заголовке и показанном анонсе."""
    if not text or not text.strip():
        return ""

    seen_text = f"{title}\n{exclude_seen_text}"
    seen_keys = _street_name_keys(seen_text)
    seen_has_houses = bool(_RE_HOUSE_NUMBERS.search(seen_text))
    seen_house_tokens = set(_RE_ADDR_TOKENS.findall(_fold_yo(seen_text)))
    title_folded = _fold_yo(title.strip())

    raw_chunks: list[str] = []
    for line in text.splitlines():
        cleaned_line = clean_media_boilerplate(_normalize_sentence_spacing(line))
        if not cleaned_line:
            continue
        for sent in _split_sentences(cleaned_line):
            part = sent.strip()
            if part:
                raw_chunks.append(part)

    selected: list[str] = []
    seen_chunks: set[str] = set()
    expect_address_continuation = False

    for chunk in raw_chunks:
        chunk_folded = _fold_yo(chunk)
        if chunk_folded == title_folded or chunk_folded in seen_chunks:
            expect_address_continuation = False
            continue

        chunk_has_streets = has_street_details(chunk)
        is_bullet_addr = expect_address_continuation and (
            chunk.startswith(("•", "·", "-", "—", "*", "▪")) or bool(re.search(r"\d+", chunk))
        )
        if not chunk_has_streets and not is_bullet_addr:
            expect_address_continuation = False
            continue

        chunk_keys = _street_name_keys(chunk)
        chunk_tokens = set(_RE_ADDR_TOKENS.findall(chunk_folded))
        adds_new_street = bool(chunk_keys - seen_keys)
        adds_houses = bool(_RE_HOUSE_NUMBERS.search(chunk)) and not seen_has_houses
        adds_new_house_numbers = bool(chunk_keys & seen_keys) and bool(chunk_tokens - seen_house_tokens)
        if not adds_new_street and not adds_houses and not adds_new_house_numbers and not is_bullet_addr:
            expect_address_continuation = chunk.endswith((":", ";"))
            continue

        compact = _trim_address_intro(chunk, max_len)
        seen_chunks.add(chunk_folded)
        seen_keys.update(chunk_keys)
        seen_house_tokens.update(chunk_tokens)
        if _RE_HOUSE_NUMBERS.search(compact):
            seen_has_houses = True
        selected.append(compact)
        expect_address_continuation = chunk.endswith((":", ";"))

        if max_len is not None and sum(len(item) for item in selected) >= max_len:
            break

    if not selected:
        return ""

    joined = " ".join(selected)
    joined = re.sub(r"\s{2,}", " ", joined).strip()
    if max_len is None:
        return joined
    return truncate_text(joined, max_len)


def score_news_importance(
    title: str,
    summary: str = "",
    categories: list[str] | None = None,
    *,
    cluster_size: int = 1,
    item_scope: str = "local",
) -> tuple[int, list[str]]:
    """Оценивает важность новости для города или страны (учитывая охват СМИ, темы и анти-спам)."""
    title_folded = _fold_yo(title).strip()
    body_folded = _fold_yo(f"{title}\n{summary}\n{' '.join(categories or [])}")

    score = 0
    reasons: list[str] = []

    if cluster_size >= 3:
        score += 5
        reasons.append(f"+5:{cluster_size} СМИ")
    elif cluster_size == 2:
        score += 3
        reasons.append("+3:2 СМИ")

    positive_rules = _NATIONAL_POSITIVE_RULES if item_scope == "national" else _IMPORTANCE_POSITIVE_RULES
    for name, weight, pattern in positive_rules:
        if pattern.search(body_folded):
            score += weight
            reasons.append(f"+{weight}:{name}")

    for name, weight, pattern in _IMPORTANCE_NEGATIVE_TITLE_RULES:
        if pattern.search(title_folded):
            score += weight
            reasons.append(f"{weight}:{name}")

    if item_scope == "national":
        is_vrn = "воронеж" in body_folded
        for name, weight, pattern in _NATIONAL_NEGATIVE_TITLE_RULES:
            if name == "другой регион" and is_vrn:
                continue
            if pattern.search(title_folded):
                score += weight
                reasons.append(f"{weight}:{name}")

    for name, weight, pattern in _IMPORTANCE_NEGATIVE_ANY_RULES:
        if pattern.search(body_folded):
            score += weight
            reasons.append(f"{weight}:{name}")

    if len(title_folded.split()) < 3 and score <= 0:
        score -= 3
        reasons.append("-3:малоинформативно")

    return score, reasons


def truncate_text(text: str, max_len: int) -> str:
    """Обрезает текст по границе слова с многоточием."""
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text
    if max_len <= 3:
        return text[:max_len]
    cut = text[: max_len - 1].rstrip()
    last_space = cut.rfind(" ")
    if last_space >= int(max_len * 0.55):
        cut = cut[:last_space].rstrip(" ,;:-")
    return f"{cut}…"


_RE_SENTENCE_SPLIT = re.compile(r"(?<=[.!?…])\s+")
_RE_MISSING_SENT_SPACE = re.compile(r"([а-яёa-z0-9»\")])([.!?])([А-ЯЁA-Z«\"])")
_RE_DANGLING_LEAD = re.compile(
    r"^(?:он|она|оно|они|его|ее|её|их|об\s+этом|по\s+(?:его|ее|её|их)\s+словам|при\s+этом|также)\b",
    re.IGNORECASE,
)


def _normalize_sentence_spacing(text: str) -> str:
    return _RE_MISSING_SENT_SPACE.sub(r"\1\2 \3", text)


def _strip_leading_title_duplicate(summary: str, raw_title: str) -> str:
    if not summary or not raw_title:
        return summary
    if _fold_yo(summary) == _fold_yo(raw_title):
        return ""
    sentences = _split_sentences(summary.strip())
    if len(sentences) >= 2 and titles_are_similar(sentences[0], raw_title, threshold=0.80):
        return " ".join(sentences[1:]).strip()
    return summary


def _drop_incomplete_trailing_fragment(text: str) -> str:
    """Убирает оборванный на полуслове хвост (например '... 65%. Та' или '...…'), если есть полные предложения."""
    cleaned = _normalize_sentence_spacing(text.strip())
    if not cleaned:
        return ""
    sentences = _split_sentences(cleaned)
    if len(sentences) >= 2:
        last = sentences[-1].strip()
        if last.endswith(("…", "...")) or last[-1] not in ".!?»\")":
            complete = [s for s in sentences[:-1] if not s.strip().endswith(("…", "..."))]
            if complete:
                return " ".join(complete).strip()
    return cleaned


def _fit_complete_sentences(text: str, max_len: int) -> str:
    """Подбирает целые законченные предложения в пределах max_len без обрыва посередине."""
    if max_len <= 0:
        return ""
    cleaned = _drop_incomplete_trailing_fragment(text)
    if not cleaned:
        return ""
    if len(cleaned) <= max_len:
        return cleaned

    sentences = [s for s in _split_sentences(cleaned) if not s.strip().endswith(("…", "..."))]
    if not sentences:
        sentences = _split_sentences(cleaned)

    selected: list[str] = []
    for sent in sentences:
        candidate = " ".join([*selected, sent]).strip()
        if len(candidate) <= max_len:
            selected.append(sent)
        else:
            break

    if selected:
        return " ".join(selected).strip()
    return truncate_text(cleaned, max_len)


def _clean_rich_body(raw: str, raw_title: str) -> str:
    lines = [clean_media_boilerplate(line) for line in raw.splitlines() if line.strip()]
    title_folded = _fold_yo(raw_title.strip())
    kept: list[str] = []
    for line in lines:
        if not line:
            continue
        if (
            title_folded
            and len(line) <= len(raw_title.strip()) + 40
            and titles_are_similar(line, raw_title, threshold=0.88)
        ):
            continue
        kept.append(line)
    joined = " ".join(kept)
    joined = re.sub(r"\s{2,}", " ", joined).strip()
    return _strip_leading_title_duplicate(_normalize_sentence_spacing(joined), raw_title)


def _choose_preferred_body(item: NewsItem, raw_title: str) -> str:
    """Выбирает самый связный и полный текст анонса из summary и full_text."""
    raw_summary = (item.summary or "").strip()
    summary_clean = clean_media_boilerplate(raw_summary) if raw_summary else ""
    summary_clean = _strip_leading_title_duplicate(_normalize_sentence_spacing(summary_clean), raw_title)
    summary_clean = _drop_incomplete_trailing_fragment(summary_clean)

    raw_full = (item.full_text or "").strip()
    full_clean = _clean_rich_body(raw_full, raw_title) if raw_full else ""

    if not summary_clean:
        return full_clean
    if not full_clean:
        return summary_clean

    if (
        len(summary_clean) >= 45
        and not raw_summary.endswith(("…", "..."))
        and summary_clean[-1] in ".!?»\")"
        and not _RE_DANGLING_LEAD.match(summary_clean)
        and is_location_sensitive_event(item.title, item.summary)
        and has_street_details(full_clean)
        and not has_street_details(summary_clean)
    ):
        return summary_clean

    summary_is_fragment = (
        raw_summary.endswith(("…", "..."))
        or len(summary_clean) < 140
        or summary_clean[-1] not in ".!?»\")"
        or bool(_RE_DANGLING_LEAD.match(summary_clean))
    )
    if summary_is_fragment and len(full_clean) > len(summary_clean) + 30:
        return full_clean

    # Если summary закончился целым предложением, но full_text заметно богаче и начинается с него же
    if len(full_clean) > len(summary_clean) + 60 and _fold_yo(full_clean).startswith(_fold_yo(summary_clean[:60])):
        return full_clean
    return summary_clean


def extract_complete_news_lead(
    item: NewsItem,
    *,
    raw_title: str = "",
    max_len: int = 500,
) -> str:
    """Возвращает связный лид новости из целых предложений для карточки и предпросмотра."""
    title_ref = raw_title or clean_editorial_title(item.title) or item.title.strip()
    body = _choose_preferred_body(item, title_ref)
    if not body:
        return ""
    return _fit_complete_sentences(body, max_len)


def split_complete_sentences(text: str) -> list[str]:
    """Делит текст на законченные предложения с учётом русских сокращений."""
    return _split_sentences(_drop_incomplete_trailing_fragment(text))


def _split_into_paragraphs(text: str, *, min_len_for_split: int = 165) -> str:
    """Разбивает длинный сплошной анонс на 2 абзаца по границе предложения для лёгкого чтения."""
    cleaned = text.strip()
    if len(cleaned) < min_len_for_split or "\n" in cleaned:
        return cleaned
    sentences = _split_sentences(cleaned)
    if len(sentences) < 2:
        return cleaned

    mid = len(cleaned) // 2
    best_idx = 1
    best_dist = len(cleaned)
    acc = 0
    for idx in range(len(sentences) - 1):
        acc += len(sentences[idx]) + 1
        dist = abs(acc - mid)
        if dist < best_dist:
            best_dist = dist
            best_idx = idx + 1

    first = " ".join(sentences[:best_idx]).strip()
    second = " ".join(sentences[best_idx:]).strip()
    if len(first) < 35 or len(second) < 35:
        return cleaned
    return f"{first}\n\n{second}"


def _prepare_summary_and_addresses(
    item: NewsItem,
    *,
    raw_title: str,
    avail_body: int,
    summary_cap: int,
    escape_html: bool = True,
) -> tuple[str, str, bool]:
    """Подбирает связный анонс из целых предложений и полный список улиц/домов.

    Возвращает (shown_summary, address_snippet, addresses_truncated).
    """
    summary_clean = _choose_preferred_body(item, raw_title)

    summary_budget = min(summary_cap, max(0, avail_body))
    shown_summary = (
        _fit_complete_sentences(summary_clean, summary_budget)
        if (summary_clean and summary_budget >= 40)
        else ""
    )
    if shown_summary:
        shown_summary = _split_into_paragraphs(shown_summary)

    combined_source = "\n".join(part for part in (item.summary, item.full_text) if part and part.strip())
    full_addresses = extract_street_snippet(
        combined_source,
        title=raw_title,
        exclude_seen_text=shown_summary,
        max_len=None,
    )
    if not full_addresses:
        return shown_summary, "", False

    def _rendered_len(txt: str) -> int:
        return len(html.escape(txt, quote=False)) if escape_html else len(txt)

    # Сначала резервируем место под полный блок адресов «📍 ...», при необходимости ужимая анонс по предложениям
    addr_block_len = 2 + _rendered_len(full_addresses)
    if shown_summary and addr_block_len + _rendered_len(shown_summary) + 2 > avail_body:
        rem_summary = avail_body - addr_block_len - 2
        if rem_summary >= 40 and summary_clean:
            shown_summary = _fit_complete_sentences(summary_clean, min(summary_budget, rem_summary))
            if shown_summary:
                shown_summary = _split_into_paragraphs(shown_summary)
            full_addresses = extract_street_snippet(
                combined_source,
                title=raw_title,
                exclude_seen_text=shown_summary,
                max_len=None,
            ) or full_addresses
        else:
            shown_summary = ""
            full_addresses = extract_street_snippet(
                combined_source,
                title=raw_title,
                exclude_seen_text="",
                max_len=None,
            ) or full_addresses

    summary_overhead = (_rendered_len(shown_summary) + 2) if shown_summary else 0
    addr_budget = max(0, avail_body - summary_overhead - 2)
    address_snippet = (
        truncate_text(full_addresses, addr_budget)
        if len(full_addresses) > addr_budget
        else full_addresses
    )
    addresses_truncated = len(address_snippet) < len(full_addresses)
    return shown_summary, address_snippet, addresses_truncated


DEFAULT_SOCIAL_LINKS: tuple[tuple[str, str], ...] = (
    ("Telegram", "https://t.me/chestno_vrn"),
    ("MAX", "https://max.ru/channel_chestno_vrn"),
    ("ВК", "https://vk.ru/chesno_vrn"),
)


def build_social_links_html(links: tuple[tuple[str, str], ...] | None = None) -> str:
    """Формирует кликабельную строку «Мы в: Telegram • MAX • ВК» в HTML."""
    entries = DEFAULT_SOCIAL_LINKS if links is None else links
    parts = [
        f'<a href="{html.escape(url.strip(), quote=True)}">{html.escape(label.strip(), quote=False)}</a>'
        for label, url in entries
        if label.strip() and url.strip()
    ]
    if not parts:
        return ""
    return f"📲 Мы в: {' • '.join(parts)}"


def _is_vk_social_link(label: str, url: str) -> bool:
    """Проверяет, ведёт ли ссылка в ВКонтакте (чтобы не дублировать самоссылку в постах ВК)."""
    norm_label = label.strip().lower()
    if norm_label in {"вк", "vk", "вконтакте", "vkontakte"}:
        return True
    try:
        host = urlsplit(url.strip()).netloc.lower()
    except ValueError:
        host = ""
    if host.startswith("www."):
        host = host[4:]
    return host in {"vk.com", "vk.ru"}


def build_social_links_vk(links: tuple[tuple[str, str], ...] | None = None) -> str:
    """Формирует блок «Наши каналы» с прямыми ссылками для стены ВК (без самоссылки на ВК)."""
    entries = DEFAULT_SOCIAL_LINKS if links is None else links
    lines: list[str] = []
    for label, url in entries:
        clean_label = label.strip()
        clean_url = url.strip()
        if not clean_label or not clean_url:
            continue
        if _is_vk_social_link(clean_label, clean_url):
            continue
        lines.append(f"{clean_label}: {clean_url}")
    if not lines:
        return ""
    return "📲 Наши каналы:\n" + "\n".join(lines)


def format_telegram_post(
    item: NewsItem,
    *,
    max_length: int = 1024,
    tz_name: str = "Europe/Moscow",
    include_source: bool = False,
    include_timestamp: bool = False,
    social_links: tuple[tuple[str, str], ...] | None = None,
) -> str:
    """Формирует HTML-сообщение для Telegram в стандарте «ЧЕСТНО | ВРН»."""
    item_scope = getattr(item, "scope", "local")
    emoji = (
        "🚨"
        if item.is_urgent
        else _pick_emoji(item.categories, item.title, item.summary, item_scope=item_scope)
    )

    time_only = ""
    if include_timestamp and item.published_at is not None:
        try:
            dt_local = item.published_at.astimezone(ZoneInfo(tz_name))
            time_only = dt_local.strftime("%d.%m.%Y %H:%M")
        except Exception:
            time_only = ""

    tags = build_hashtags(
        item.categories,
        item.default_tag,
        title=item.title,
        summary=item.summary,
        item_scope=item_scope,
    )
    tags_line = f"🏷 {' '.join(tags)}" if tags else ""

    if include_source:
        escaped_source = html.escape(item.source_name, quote=False)
        escaped_url = html.escape(item.url, quote=True)
        time_suffix = f" · {time_only}" if time_only else ""
        source_line = (
            f'Источник: <a href="{escaped_url}">{escaped_source}</a>'
            f"{html.escape(time_suffix, quote=False)}"
        )
        footer_parts = [part for part in (source_line, tags_line) if part]
    else:
        if tags_line and time_only:
            footer_parts = [f"{tags_line} · {html.escape(time_only, quote=False)}"]
        elif tags_line:
            footer_parts = [tags_line]
        elif time_only:
            footer_parts = [html.escape(time_only, quote=False)]
        else:
            footer_parts = []

    social_line = build_social_links_html(social_links)
    if social_line:
        footer_parts.append(social_line)

    footer = "\n".join(footer_parts)

    def _join_sections(*parts: str) -> str:
        return "\n\n".join(part for part in parts if part)

    raw_title = clean_editorial_title(item.title) or item.title.strip()
    header = f"{emoji} <b>{html.escape(raw_title, quote=False)}</b>"
    min_overhead = len(f"{emoji} <b></b>")

    footer_sep = f"\n\n{footer}" if footer else ""
    min_overhead += len(footer_sep)
    if len(_join_sections(header, footer)) > max_length:
        avail_title = max(20, max_length - min_overhead - 16)
        raw_title = truncate_text(raw_title, avail_title)
        header = f"{emoji} <b>{html.escape(raw_title, quote=False)}</b>"
        return _join_sections(header, footer)[:max_length]

    static_len = len(header) + len(footer_sep) + 2
    avail_body = max_length - static_len
    if avail_body < 40:
        return _join_sections(header, footer)

    summary_cap = 380 if max_length <= 1024 else 900
    shown_summary, address_snippet, _ = _prepare_summary_and_addresses(
        item,
        raw_title=raw_title,
        avail_body=avail_body,
        summary_cap=summary_cap,
        escape_html=True,
    )

    address_block = (
        f"📍 {html.escape(address_snippet, quote=False)}"
        if address_snippet
        else ""
    )

    escaped_summary = html.escape(shown_summary, quote=False) if shown_summary else ""
    while (
        escaped_summary
        and len(_join_sections(header, escaped_summary, address_block, footer)) > max_length
        and len(shown_summary) > 20
    ):
        trimmed_by_sent = _fit_complete_sentences(shown_summary, len(shown_summary) - 20)
        if trimmed_by_sent and len(trimmed_by_sent) < len(shown_summary):
            shown_summary = trimmed_by_sent
        else:
            shown_summary = truncate_text(shown_summary, len(shown_summary) - 20)
        escaped_summary = html.escape(shown_summary, quote=False)

    while (
        address_block
        and len(_join_sections(header, escaped_summary, address_block, footer)) > max_length
        and len(address_snippet) > 30
    ):
        address_snippet = truncate_text(address_snippet, len(address_snippet) - 20)
        address_block = f"📍 {html.escape(address_snippet, quote=False)}"

    result = _join_sections(header, escaped_summary, address_block, footer)
    if len(result) > max_length:
        result = _join_sections(header, address_block or escaped_summary, footer)[:max_length]
    return result


def addresses_exceed_limit(
    item: NewsItem,
    *,
    max_length: int = 1024,
    tz_name: str = "Europe/Moscow",
    include_source: bool = False,
    include_timestamp: bool = False,
    social_links: tuple[tuple[str, str], ...] | None = None,
) -> bool:
    """Проверяет, вынужден ли пост с фото обрезать полный список улиц и домов из-за лимита max_length."""
    full_post = format_telegram_post(
        item,
        max_length=4096,
        tz_name=tz_name,
        include_source=include_source,
        include_timestamp=include_timestamp,
        social_links=social_links,
    )
    if len(full_post) <= max_length:
        return False

    raw_title = clean_editorial_title(item.title) or item.title.strip()
    combined_source = "\n".join(part for part in (item.summary, item.full_text) if part and part.strip())
    full_addresses = extract_street_snippet(
        combined_source,
        title=raw_title,
        exclude_seen_text="",
        max_len=None,
    )
    if not full_addresses:
        return False

    limited_post = format_telegram_post(
        item,
        max_length=max_length,
        tz_name=tz_name,
        include_source=include_source,
        include_timestamp=include_timestamp,
        social_links=social_links,
    )
    # Если без обрезки адресов в 1024-символьной подписи не поместился весь перечень улиц/домов
    plain_limited = strip_html(limited_post)
    plain_full = strip_html(full_post)
    addr_match_full = re.search(r"📍\s*(.+)", plain_full)
    if not addr_match_full:
        return False
    addr_line_full = addr_match_full.group(1).strip()
    return addr_line_full not in plain_limited


def format_vk_post(
    item: NewsItem,
    *,
    max_length: int = 8000,
    tz_name: str = "Europe/Moscow",
    include_source: bool = False,
    include_timestamp: bool = False,
    social_links: tuple[tuple[str, str], ...] | None = None,
) -> str:
    """Формирует текстовый пост для стены сообщества ВКонтакте в стандарте «ЧЕСТНО | ВРН»."""
    item_scope = getattr(item, "scope", "local")
    emoji = (
        "🚨"
        if item.is_urgent
        else _pick_emoji(item.categories, item.title, item.summary, item_scope=item_scope)
    )

    time_only = ""
    if include_timestamp and item.published_at is not None:
        try:
            dt_local = item.published_at.astimezone(ZoneInfo(tz_name))
            time_only = dt_local.strftime("%d.%m.%Y %H:%M")
        except Exception:
            time_only = ""

    tags = build_hashtags(
        item.categories,
        item.default_tag,
        title=item.title,
        summary=item.summary,
        item_scope=item_scope,
    )
    tags_line = f"🏷 {' '.join(tags)}" if tags else ""

    if include_source:
        time_suffix = f" · {time_only}" if time_only else ""
        source_line = f"Источник: {item.source_name}{time_suffix}\n{item.url}"
        footer_parts = [part for part in (source_line, tags_line) if part]
    else:
        if tags_line and time_only:
            footer_parts = [f"{tags_line} · {time_only}"]
        elif tags_line:
            footer_parts = [tags_line]
        elif time_only:
            footer_parts = [time_only]
        else:
            footer_parts = []

    social_line = build_social_links_vk(social_links)
    if social_line:
        footer_parts.append(social_line)

    footer = "\n".join(footer_parts)
    raw_title = clean_editorial_title(item.title) or item.title.strip()
    header = f"{emoji} {raw_title}"

    footer_sep = f"\n\n{footer}" if footer else ""
    avail_body = max(200, max_length - len(header) - len(footer_sep) - 2)
    shown_summary, address_snippet, _ = _prepare_summary_and_addresses(
        item,
        raw_title=raw_title,
        avail_body=avail_body,
        summary_cap=1000,
        escape_html=False,
    )

    sections = [header]
    if shown_summary:
        sections.append(shown_summary)
    if address_snippet:
        sections.append(f"📍 {address_snippet}")
    if footer:
        sections.append(footer)

    text = "\n\n".join(sections)
    if len(text) <= max_length:
        return text
    return truncate_text(text, max_length)


def _replace_social_footer_for_vk(match: re.Match[str]) -> str:
    """Переводит HTML-строку «📲 Мы в: ...» в аккуратный блок «📲 Наши каналы:» для ВК."""
    line_body = match.group(1)
    pairs = [
        (html.unescape(re.sub(r"<[^>]+>", "", label)).strip(), html.unescape(url).strip())
        for url, label in re.findall(r"<a\s+href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", line_body, flags=re.I | re.S)
    ]
    if not pairs:
        return match.group(0)
    vk_block = build_social_links_vk(tuple(pairs))
    return vk_block


def telegram_html_to_vk_text(html_text: str) -> str:
    """Преобразует HTML-пост Telegram (утренняя сводка/дайджест) в чистый текст для ВК."""
    text = re.sub(r"^📲\s*Мы в:\s*(.+)$", _replace_social_footer_for_vk, html_text, flags=re.M)
    text = re.sub(r"<a\s+href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", r"\2 (\1)", text, flags=re.I | re.S)
    text = re.sub(r"</?(?:b|strong|i|em|u|s|code|pre|blockquote)>", "", text, flags=re.I)
    return html.unescape(text).strip()
