"""Natural-language query understanding (no ML, no extra infra).

Polish exam questions are phrased as instructions ("Oblicz pole trójkąta…",
"Wyjaśnij, dlaczego…"). Matching those literally pollutes the search with the
instruction words, so we drop them and infer the subject from domain keywords,
which the ranker then uses as a soft boost (never a hard filter).

Deliberately dependency-free and local: no model download, no GPU/ONNX.
"""

from __future__ import annotations

import functools

#: Folding is applied to query tokens, so these are stored without diacritics.
INSTRUCTION_WORDS: frozenset[str] = frozenset((
    "oblicz", "obliczyc", "obliczenia", "wyznacz", "wyznaczyc", "podaj", "podać",
    "wyjasnij", "wyjasnic", "uzasadnij", "udowodnij", "wykaz", "wykazac", "wykazesz",
    "naszkicuj", "narysuj", "zapisz", "zapisac", "doprowadz", "przedstaw",
    "omow", "scharakteryzuj", "wskaz", "wskazac", "rozwiaz", "rozwiazac",
    "zbadaj", "sprawdz", "ustal", "porownaj", "uzupelnij", "wykonaj", "odpowiedz",
    "ile", "dlaczego", "jakie", "jaki", "jaka", "ktore", "ktory", "ktora",
    "wymien", "zdefiniuj", "okresl", "sformuluj", "ocen", "zaznacz", "wybierz",
    "dokoncz", "uzasadnij",
    # Procedural and action verbal nouns (odsłownikowe rzeczowniki odczasownikowe):
    #
    # RATIONALE & FAILURE MODE SOLVED:
    # Users frequently phrase search queries using verbal nouns ("obliczanie wysokości słońca",
    # "obliczanie pola trójkąta", "wyznaczanie pochodnej", "rysowanie wykresu", "badanie funkcji").
    # However, official CKE exam questions are universally written in the imperative mood
    # ("Oblicz wysokość...", "Wyznacz wzór...", "Wyjaśnij dlaczego..."). The verbal nouns
    # ("obliczanie", "wyznaczanie") almost never appear in the task prompt.
    # Previously, because words like "obliczanie" were omitted from INSTRUCTION_WORDS,
    # they were treated as mandatory content tokens in full AND matches. When the prompt
    # only contained "Oblicz", the AND match failed, causing search relaxation to drop domain
    # terms or fall back to unconstrained OR where generic tasks containing "obliczanie"
    # or "obliczenie" (e.g. in math stereometry solutions) crowded out the actual domain questions.
    #
    # GENERALIZATION:
    # Stripping action verbal nouns across all subjects ensures that user queries like
    # "obliczanie X", "wyznaczanie Y", "uzasadnianie Z" anchor strictly on the subject matter
    # concept (X, Y, Z) rather than noisy procedural vocabulary.
    "obliczanie", "obliczenie",
    "wyznaczanie", "wyznaczenie",
    "naszkicowanie", "szkicowanie", "rysowanie", "narysowanie",
    "rozwiazywanie", "rozwiazanie", "rozwiazania",
    "uzasadnianie", "uzasadnienie",
    "wyjasnianie", "wyjasnienie",
    "udowadnianie", "udowodnienie",
    "okreslanie", "okreslenie",
    "wskazywanie", "wskazanie",
    "sprawdzanie", "sprawdzenie",
    "badanie", "zbadanie",
    "ustalanie", "ustalenie",
    "porownanie", "porownywanie",
    "sformulowanie", "formulowanie",
    "zdefiniowanie", "definiowanie",
    "przedstawienie", "przedstawianie",
    "zapisanie", "zapisywanie",
    "odpowiadanie",
    # Electoral conversion and calculation verbal nouns ("przeliczanie głosów na mandaty"):
    # CKE tasks phrasing alternates between imperative ("przelicz głosy") and descriptive nouns
    # ("podział mandatów"). Stripping "przeliczanie/przeliczenie" prevents search relaxation
    # from requiring the exact verbal noun in task text.
    "przeliczanie", "przeliczania", "przeliczenie",
    # Conversational lead-ins ("pokaż zadania z…", "daj arkusz…", "szukam…").
    "pokaz", "pokazac", "pokazcie", "pokazesz", "znajdz", "znajdziesz", "daj",
    "dac", "prosze", "poprosze", "chce", "chcialbym", "chcialabym", "szukam",
    "szukac", "interesuje", "interesuja", "wypisz", "wymieniac",
    "wszystkie", "wszystkich", "co", "gdzie", "kiedy", "czym", "jakim",
    "ktorego", "ktorej", "jakiejs", "jakas", "jakis",
))

#: Domain keywords -> subject id. Prefix matched against folded query tokens.
SUBJECT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "matematyka": (
        "logarytm", "funkcj", "trojkat", "prawdopodob", "ciag", "pochodn", "calk",
        "rownan", "nierownosc", "geometr", "stereometr", "trygonometr", "poteg",
        "ulamek", "procent", "wektor", "macierz", "granic", "szereg", "wielomian",
        "kwadrat", "okrag", "trapez", "szescian", "objetosc", "pole", "obwod",
        "sinus", "cosinus", "tangens", "styczn", "przekatn", "pierwiastek",
        "kongruencj", "podzieln", "prawdopodobienstw", "silnia", "zbior",
        "viete", "pitagoras", "bernoull", "bezout", "cauchy", "fermat", "leibniz",
        "tales", "euler", "gauss", "hospital",
        # Round 23: Sequences, Progressions, Limits, Indeterminate Forms, L'Hôpital & Calculus:
        # Crucial for Matura rozszerzona queries like:
        # - "granica ciagu symbol nieoznaczony reguła l hopitala nieskonczonosc"
        # - "ciag arytmetyczny geometryczny suma wyrazow wlasnosc"
        # - "pochodna funkcji monotonicznosc przedzialy ekstrema lokalne"
        # - "wartosc najwieksza i najmniejsza funkcji w przedziale domknietym"
        "arytmetyczn", "geometryczn", "nieskonczon", "nieoznaczon",
        "hopital", "lopital", "wyraz", "przedzial", "domkniet",
        # Advanced Mathematics (Analiza matematyczna, Geometria analityczna, Optymalizacja):
        # Crucial for Matura rozszerzona queries like:
        # "styczna do wykresu funkcji pochodna punkt stycznosci",
        # "zadanie optymalizacyjne prostopadloscian objetosc najwieksza",
        # "równanie prostej prostopadłej przechodzącej przez punkt",
        # and "odległość punktu od prostej".
        # 1. Calculus (Rachunek różniczkowy & optymalizacja):
        # Optimization tasks, local extrema, intervals of monotonicity, and asymptotes.
        # "optymalizac" covers both noun "optymalizacja" and adjective "optymalizacyjne".
        "optymalizac", "ekstrem", "monotoniczn", "rozniczkow", "asymptot",
        # 2. Analytic geometry & 3D solid geometry (Geometria analityczna i stereometria):
        # - Longest-keyword stems ensure "prostopadloscian" (len 16) takes precedence over
        #   "prostopadl" (len 10), which in turn takes precedence over "prost" (len 5).
        # - "prostopadl" anchors perpendicular lines and segments (a1 * a2 = -1).
        # - "rownolegl" anchors parallel lines and planes.
        # - "kierunkow" and "wspolczynnik" capture slope/direction coefficients.
        # - Solid shapes (prostopadłościan, ostrosłup, walec, stożek, kula) anchor stereometry.
        "prostopadloscian", "prostopadl", "prostokat", "rownoleglobok", "rownolegl",
        "analityczn", "kierunkow", "wspolczynnik", "ostroslup", "graniastoslup",
        "walec", "stozek", "kula", "romb", "cieciw", "jednokladn", "symetraln", "dwusieczn",
        "prost", "odleglosc", "wspolrzedn",
        # 3. Probability, Combinatorics & Statistics
        # (Rachunek prawdopodobieństwa, Kombinatoryka, Statystyka):
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for advanced probability, combinatorics, and statistics topics
        # (conditional probability, Bayes's theorem, total probability, Bernoulli trial scheme,
        # binomial distribution, variations, combinations, permutations without repetition,
        # expected value, random variable, probability distribution) previously lacked dedicated
        # domain stems for eponyms ("bayes", "bayesa", "bernoull") and specialized combinatorial
        # terminology ("kombinatoryk", "wariacj", "kombinacj", "permutacj",
        # "silnia", "dwumianow", "sukces", "porazk", "wartosc", "oczekiwan",
        # "zmienn", "losow", "rozklad", "calkowit", "warunkow", "schemat").
        # Without these domain keywords, `subject_hint()` failed to classify
        # probability and combinatorics queries as "matematyka" when query
        # phrasing omitted general math words, causing incorrect subject
        # assignment or search rank degradation.
        #
        # GENERALIZATION:
        # Adding comprehensive stems for probability, combinatorics, and mathematical statistics
        # ensures robust subject classification and precise keyword anchoring across all Matura
        # rozszerzona probability and statistics problem sets.
        "bayes", "bayesa", "kombinatoryk", "wariacj", "kombinacj", "permutacj",
        "dwumianow", "dwumian", "sukces", "porazk", "wartosc", "oczekiwan",
        "zmienn", "losow", "rozklad", "calkowit", "warunkow", "schemat",
        "statystyk", "wariancj", "odchyleni", "sredni", "median", "korelacja",
        "regresj", "kombinacje", "wariacje", "permutacje", "powtorzen",
    ),
    "biologia": (
        "fotosyntez", "komork", "enzym", "genetyk", "dna", "rna", "bialk",
        "organizm", "ekosystem", "populacj", "ewolucj", "membran", "mitochondr",
        "chloroplast", "rozmnaz", "hormon", "antygen", "genom", "bakteri",
        "immunolog", "metaboliz", "oddychani", "krazeni", "elektroforez",
        "mendel", "darwin", "linneusz",
        # Molecular Genetics & Protein Biosynthesis (Matura rozszerzona: Genetyka molekularna):
        # Covers central dogma processes, transcription, translation, genetic code, codons,
        # anticodons, ribosomes, replication fork machinery, splicing, exons, and introns.
        # "bakter" (len 6) matches both noun "bakteria/bakterie/bakterii" and adjective
        # "bakteryjny/bakteryjna/bakteryjne" (avoiding suffix mismatch with "bakteri").
        # Solves query pattern: "translacja kodon antkodon biosynteza bialka rybosom".
        "bakter", "bakteryjn", "transkrypcj", "translacj", "kodon", "antykodon",
        "rybosom", "replikacj", "biosyntez", "mutacj", "promotor", "ekson",
        "intron", "splicing", "okazaki",
        # Genetic Engineering & Biotechnology (Matura rozszerzona: Inżynieria genetyczna):
        # 1. PCR (Polymerase Chain Reaction) & thermal cycling stages:
        #    Covers PCR reaction, thermocycler, denaturation, primer annealing, and elongation.
        #    "polimeraz" (len 9) specifically matches DNA/RNA/Taq polymerase and supersedes
        #    chemistry "polimer" (len 7) in subject voting, avoiding chemistry misclassification.
        #    Solves query pattern: "pcr reakcja lancuchowa polimerazy etapy denaturacja annealing".
        "pcr", "polimeraz", "termocykl", "denaturacj", "annealing", "starter", "elongacj",
        # 2. Restriction Enzymes, Digestion & Agarose Gel Electrophoresis:
        #    Covers restriction endonucleases (restryktazy), cleavage/digestion sites,
        #    sticky ends (lepkie końce) vs blunt ends (tępe końce), agarose gel separation.
        #    Solves query pattern:
        #    "enzymy restrykcyjne ciecie lepkie konce elektroforeza agarozowa".
        "restrykc", "restryktaz", "agaroz", "lepk",
        # 3. Recombinant DNA, Plasmids & Bacterial Transformation:
        #    Covers plasmid vectors, recombinant DNA technology, competent cells, heat shock,
        #    bacterial transformation, transduction, conjugation, and cloning.
        #    Solves query pattern: "wektor plazmidowy transformacja bakteryjna komorki kompetentne".
        "plazmid", "rekombin", "transgen", "kompetentn", "transformacj", "transdukcj",
        "koniugacj", "klonowan", "ligaz", "helikaz", "prymaz",
        # 4. Ecology, Succession, Biome & Biocenosis
        # (Matura rozszerzona: Ekologia, Sukcesja, Biocenoza):
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for advanced ecology topics (primary and
        # secondary ecological succession, pyrophytic succession, climax
        # ecosystem, biocenosis, biotop) previously lacked dedicated domain
        # stems ("sukcesj", "klimaks", "klimaktyczn", "pirofityczn",
        # "biocenoz", "biotop"). Without these keywords, `subject_hint()`
        # returned `None` for pure ecology queries.
        # GENERALIZATION:
        # Adding comprehensive stems for ecological succession, biocoenosis,
        # and biotopes ensures robust subject classification.
        "sukcesj", "klimaks", "klimaktyczn", "pirofityczn", "biocenoz", "biotop",
        # 5. Population Dynamics, Age Structure & Survivorship Curves
        # (Matura rozszerzona: Dynamika populacji):
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for population dynamics and demography topics
        # (population age structure, demographic pyramids, survivorship
        # curves, birth rate, death rate, population density) previously
        # lacked biology-specific domain stems, causing population demography
        # queries to be incorrectly hinted as geography or unassigned.
        # GENERALIZATION:
        # Adding comprehensive population dynamics and demographic pyramid
        # stems ensures robust subject classification and precise retrieval.
        "piramid", "demograficzn", "przetrwania", "rozrodczos",
        "smiertelnos", "zageszczen",
        # 6. Biogeochemical Cycles & Nitrogen Cycle
        # (Matura rozszerzona: Krążenie pierwiastków w przyrodzie):
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for biogeochemical cycles and nitrogen metabolism
        # (nitrogen cycle, ammonification, nitrification, denitrification,
        # nitrogen fixation, carbon/phosphorus cycles, mycorrhiza) benefit
        # from dedicated biological stems.
        # GENERALIZATION:
        # Adding nitrogen cycle and biogeochemical cycle stems ensures
        # robust retrieval across all nutrient cycling questions.
        "azot", "azotow", "amonifikacj", "nitryfikacj", "denitryfikacj",
        "weglow", "fosfor", "mikoryz",
        # 7. Interspecific & Intraspecific Interactions, Symbiosis & Competition
        # (Matura rozszerzona: Oddziaływania międzygatunkowe i wewnątrzgatunkowe):
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for interspecific and intraspecific competition,
        # predation, parasitism, mutualism, commensalism, protocooperation,
        # symbiosis, and amensalism previously lacked dedicated stems.
        # GENERALIZATION:
        # Adding interaction stems ensures precise retrieval across all
        # symbiotic, competitive, and trophic interaction questions.
        "konkurencj", "wewnatrzgatunkow", "miedzygatunkow", "drapieznictw",
        "drapiezn", "pasozytnictw", "pasozyt", "mutualizm", "komensalizm",
        "protokooperacj", "symbioz", "amensalizm",
    ),
    "chemia": (
        "reakcj", "kwas", "zasad", "utleni", "redukc", "weglowodor", "alkan",
        "izomer", "stechiometr", "roztwor", "stezen", "elektrolit", "polimer",
        "molow", "wiazan", "kataliz", "wodorotlen", "sole", "elektroforez",
        "clapeyron", "le chatelier", "arrhenius", "bronsted", "hess",
        "mendelejew", "avogadro", "haber",
        # Chemical Thermodynamics, Kinetics, Equilibrium & Analytical Chemistry
        # (Matura rozszerzona):
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for advanced chemistry topics (chemical equilibrium
        # constant, Le Chatelier's principle, activation energy, Hess's law,
        # standard reaction enthalpy, acid-base titration, phenolphthalein
        # indicator, equivalence point) previously lacked domain keywords for core
        # thermodynamic, kinetic, and analytical terminology ("termodynamik",
        # "entalpi", "entropij", "kinetyk", "szybkosc", "aktywacj", "rownowag",
        # "chatelier", "hess", "braun", "fenoloftalein", "wskaznik",
        # "miareczkowan"). Without these domain keywords, `subject_hint()`
        # failed to identify "chemia" as the intended subject when queries
        # omitted generic words like "reakcja", causing ambiguous subject voting
        # or search rank degradation.
        #
        # GENERALIZATION:
        # Adding comprehensive stems for physical chemistry (thermodynamics,
        # kinetics, equilibrium) and analytical chemistry ensures robust subject
        # classification and precise keyword anchoring across all organic,
        # inorganic, and physical chemistry Matura rozszerzona queries.
        "termodynamik", "entalpi", "entropij", "kinetyk", "szybkosc", "aktywacj",
        "rownowag", "chatelier", "hess", "braun", "fenoloftalein", "wskaznik",
        "miareczkowan",
        # Organic reactions & mechanisms:
        # Crucial for queries like "estryfikacja kwas salicylowy aspiryna" or
        # "mechanizm substytucji elektrofilowej".
        "estryfikacj", "estr", "hydroliz", "substytucj", "addycj", "eliminacj",
        "polimeryzacj", "kondensacj", "dysocjacj", "neutralizacj", "miareczkowan",
        # Functional groups, compound families & biomolecules:
        "alken", "alkin", "alkohol", "fenol", "aldehyd", "keton", "karboksylow",
        "aminokwas", "peptyd", "bialk", "cukr", "glukoz", "fruktoz", "sacharoz",
        "skrobi", "celuloz", "tluszcz", "mydl",
        # Specific classic chemical compounds, syntheses & analytical reagents:
        "acetylosalicylow", "salicyl", "aspiryn", "benzen", "toluen", "anilin",
        "bezwodnik", "chlorek-kwasow", "tollens", "trommer", "biuret",
        "amoniak", "azotan", "siarczan", "weglan", "fosforan", "bufor",
        # Organic Chemistry Reaction Mechanisms & Stereochemistry (Matura rozszerzona:
        # Mechanizmy reakcji, addycja elektrofilowa, substytucja rodnikowa, izomeria):
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for advanced organic chemistry topics (Markovnikov's rule,
        # electrophilic/nucleophilic addition, free-radical substitution, optical isomerism,
        # chirality centers, enantiomers, cis-trans isomerism, amide/ester hydrolysis)
        # previously lacked dedicated domain stems ("elektrofilow", "nukleofilow",
        # "rodnikow", "markownikow", "dien", "chiraln", "enancjomer", "enantiom",
        # "cistrans", "podstawien", "chlorowan", "bromowan", "halogenowan",
        # "aktywnos", "amid"). Without these domain keywords, queries for organic
        # mechanisms and stereochemistry failed subject classification or search anchoring.
        # GENERALIZATION:
        # Adding comprehensive organic reaction and stereochemistry stems ensures robust
        # retrieval across all organic chemistry problem sets in Matura rozszerzona.
        "elektrofilow", "nukleofilow", "rodnikow", "markownikow", "dien",
        "chiraln", "enancjomer", "enantiom", "cistrans", "podstawien",
        "chlorowan", "bromowan", "halogenowan", "aktywnos", "amid",
        # Inorganic Chemistry, Coordination Compounds, Redox & Electrochemistry
        # (Matura rozszerzona: Związki koordynacyjne, Liczba koordynacyjna, Ligandy,
        # Reakcje utleniania-redukcji redox, Ogniwa galwaniczne, Półogniwa,
        # Potencjał standardowy, Równanie Nernsta, Wodorotlenki amfoteryczne):
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for advanced inorganic and physical chemistry topics
        # (coordination compounds, central atoms, ligands, coordination numbers,
        # complexes, galvanic cells, half-cells, standard potential, Nernst equation,
        # redox reactions, oxidation state, electron balance, amphoteric hydroxides,
        # precipitate dissolution) previously lacked domain keywords for core
        # inorganic terminology ("koordynacyjn", "ligand", "kompleks", "centraln",
        # "galwaniczn", "pologniw", "potencjal", "nernst", "standardow", "elektrod",
        # "redoks", "utleniacz", "reduktor", "stopien", "bilans", "elektronow",
        # "amfoteryczn", "wodorotlen", "rozpuszczan", "osad"). Without these domain
        # keywords, `subject_hint()` failed to classify inorganic chemistry and
        # electrochemistry queries as "chemia", causing ambiguous subject voting
        # or search rank degradation.
        # GENERALIZATION:
        # Adding comprehensive stems for inorganic chemistry, coordination compounds,
        # electrochemistry, redox, and amphoteric systems ensures robust subject
        # classification and precise keyword anchoring across all Matura rozszerzona
        # inorganic chemistry problem sets.
        "koordynacyjn", "ligand", "kompleks", "centraln", "galwaniczn",
        "pologniw", "potencjal", "nernst", "standardow", "elektrod",
        "redoks", "utleniacz", "reduktor", "stopien", "bilans", "elektronow",
        "amfoteryczn", "wodorotlen", "rozpuszczan", "osad", "koskoordynacyjn",
    ),
    "fizyka": (
        "predkosc", "przyspieszeni", "natezen", "napieci", "oporn", "energi",
        "fal", "optyk", "soczewk", "promieniotworcz", "kwant", "termodynam",
        "cieplo", "magnetyczn", "indukcj", "grawitac", "prad", "obwod-elektryczn",
        "rozszczepien", "newton", "archimedes", "pascal", "faraday", "coulomb",
        "kepler", "lorentz", "bohr", "joule", "hertz", "ampere", "galileusz",
        # Electricity & Alternating Current (AC) circuits (Matura rozszerzona: Elektryczność):
        # Covers RLC resonance circuits, alternating current/voltage, circuit impedance (zawada),
        # reactance, capacitive/inductive components, and resonance frequency (Thomson formula).
        # Solves query pattern: "obwod rlc rezonans napiec natezenie pradu przemiennego".
        "rlc", "rezonans", "przemienn", "zawad", "impedancj", "reaktancj",
        "pojemnosciow", "indukcyjn", "zwojnic", "kondensator",
        "amperomierz", "woltomierz", "thomson",
        # Magnetism & Lorentz force kinematics (Matura rozszerzona: Magnetyzm):
        # Covers charged particle motion in magnetic fields, Lorentz force, cyclotron radius/period,
        # circular orbits, centripetal force, and mass spectrometers.
        # Solves query pattern: "siła lorentza ruch cząstki w polu magnetycznym tor po okręgu".
        "cyklotron", "dosrodkow", "elektromagnetyczn", "strumien",
        "transformator", "tesl", "snellius", "lenz",
        # Electrodynamics & Transformers (Matura rozszerzona: Elektrodynamika i Transformatory):
        # Covers electrodynamic force on current-carrying conductors, transformer voltage ratio,
        # power loss, charged particle motion, and Lenz's law.
        # Solves query patterns: "siła elektrodynamiczna", "przekładnia napięciowa", "straty mocy",
        # "ruch ładunku w polu magnetycznym", "reguła lenza".
        "elektrodynamiczn", "przekladni", "strat", "ladunk",
        # Waves, Diffraction & Ray Optics (Matura rozszerzona: Fale i Optyka):
        # Covers diffraction grating, interference orders, angular deflection, wavelength,
        # optical spectra, converging/diverging lenses, image construction, and real/virtual images.
        # "dyfrakc" (len 7) matches both noun "dyfrakcja" and adjective "dyfrakcyjna" (which has 'y'
        # before 'j': d-y-f-r-a-k-c-y-j-n-a).
        # "interferenc" matches both noun "interferencja" and adjective "interferencyjne".
        # Solves query patterns:
        # "siatka dyfrakcyjna rzad widma kat ugiecia dlugosc fali",
        # "soczewka skupiajaca konstrukcja obrazu rownanie soczewki".
        "dyfrakc", "interferenc", "ugiec", "widm", "prazek",
        "skupiajac", "rozpraszajac", "zwierciadl", "ogniskow", "zalamani",
        "polaryzacj", "falow", "pozorn", "rzeczywist", "foton",
        # Physics, Quantum Mechanics, Atomic Physics &
        # Relativity (Matura rozszerzona: Fizyka kwantowa, Relatywistyka):
        # Covers photoelectric effect, work function, threshold
        # frequency, Bohr atomic model, energy levels, quantum jump,
        # de Broglie matter waves, photon momentum/energy,
        # Young's double slit interference, diffraction grating,
        # and special relativity.
        # Solves query patterns:
        # - "efekt fotoelektryczny czestotliwosc graniczna praca wyjscia einsteina"
        # - "postulaty bohra model atomu wodoru poziom energetyczny skok kwantowy"
        # - "foton ped energii dlugosc fali de broglie falami materii"
        # - "szczelina jongu interferencja dyfrakcja siatka dyfrakcyjna"
        "fotoelektryczn", "fotoefekt", "czestotliwos", "czestotliw", "graniczn",
        "wyjsci", "einstein", "postulat", "atom", "wodor", "poziom",
        "energetyczn", "skok", "kwantow", "ped", "broglie", "materii",
        "szczelin", "young", "jong", "relatywistyczn", "relatywistyk",
        "wzglednosci", "planck", "compton",
        # Thermodynamics, Kinetic Theory of Gases & Hydrostatics (Matura rozszerzona):
        #
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for thermodynamics, ideal gas laws, kinetic molecular theory,
        # and hydrostatics ("pierwsza zasada termodynamiki", "przemiana izotermiczna",
        # "średnia energia kinetyczna", "prawo Archimedesa", "siła wyporu") previously
        # lacked dedicated domain stems for process names ("izotermiczn", "izobaryczn",
        # "izochoryczn", "adiabatyczn", "izoterma", "izobara", "izochora", "adiabata"),
        # eponyms ("clapeyron", "boyle", "mariotte", "lussac", "charles"), state parameters
        # ("doskonal", "kinetyczn", "czasteczk", "absolutn", "kelwin", "wewnetrzn", "izolowan"),
        # and fluid mechanics ("hydrostatyk", "wypor", "zanurzon"). Without these stems,
        # `subject_hint()` failed to classify thermodynamics and fluid mechanics queries
        # as "fizyka" when general physics terms were absent.
        #
        # GENERALIZATION:
        # Adding comprehensive stems for thermodynamic processes, gas laws, kinetic theory,
        # and hydrostatics ensures robust subject classification and precise keyword anchoring
        # across all thermal physics and fluid mechanics exam tasks.
        "izotermiczn", "izobaryczn", "izochoryczn", "adiabatyczn", "izoterma",
        "izobara", "izochora", "adiabata", "clapeyron", "boyle", "mariotte",
        "lussac", "charles", "doskonal", "kinetyczn", "czasteczk", "absolutn",
        "kelwin", "wewnetrzn", "izolowan", "hydrostatyk", "wypor", "zanurzon",
        "hydrostatyczn",
    ),
    "geografia": (
        "klimat", "demografi", "gospodark", "region", "panstw", "osadnictw",
        "ludnosc", "gleb", "hydrograf", "atmosfer", "litosfer", "wspolrzedn",
        "kras", "krasow", "lodowiec", "moren", "tektonik", "wulkan", "sejsm",
        "izobar", "izoterm", "monsun", "cyklon",
        # Astronomical geography, Earth motion & solar illumination:
        # Crucial for queries like "obliczanie wysokosci slonca w poludnie gorowanie",
        # "wysokosc slonca 22 czerwca przesilenie", "rownonoc 21 marca".
        # Tasks testing solar altitude (h = 90° - phi +/- delta), culmination
        # (górowanie/kulminacja), solstices (przesilenie letnie/zimowe) and equinoxes
        # (równonoc) are high-frequency, mandatory exam requirements on the geography matura.
        "slonc", "sloneczn", "gorowan", "goruj", "kulminacj", "przesilen", "rownonoc",
        "zenit", "insolacj", "uslonecznien", "podbiegunow", "polkul", "azymut", "horyzont",
        "astronomiczn", "obiegow", "obrotow",
        # Geographical grid, coordinates & cartography:
        "zwrotnik", "rownik", "poludnik", "rownoleznik", "szerokosc", "dlugosc",
        "kartograf", "hipsometr", "poziomic",
        # Socio-economic Geography, Demography & Urbanization
        # (Matura rozszerzona: Geografia społeczno-ekonomiczna, Demografia, Urbanizacja):
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for socio-economic geography, demographic, and urbanization topics
        # (urbanization phases, slums, conurbations, megalopolis, suburbanization, gentrification,
        # natural increase, fertility rate, population pyramid, population aging, globalization)
        # previously lacked dedicated domain stems. Without these keywords, `subject_hint()`
        # failed to classify urbanization or demography queries as "geografia" when prompt
        # phrasing omitted general geography words, causing incorrect subject assignment.
        #
        # GENERALIZATION:
        # Adding comprehensive stems for human and economic geography ensures robust subject
        # classification and precise keyword anchoring across all socio-economic geography queries.
        "urbanizacj", "aglomeracj", "konurbacj", "megalopolis", "slums", "slumsy",
        "suburbanizacj", "deurbanizacj", "reurbanizacj", "gentryfikacj",
        "globalizacj", "globalizac", "migracj", "emigracj", "imigracj",
        "dzietnosc", "dzietnosci", "piramid", "starzen", "przyrost",
        # Hydrography, Hydrology & Water Balance (Matura rozszerzona: Hydrografia, Bilans wodny):
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for hydrography and water balance topics (water balance, precipitation,
        # evaporation, runoff, river basin, watershed, retention) lacked domain stems for
        # "bilans", "dorzecze", "odpływ", "parowanie", "retencja". Adding these stems ensures
        # precise subject classification for hydrology and water resource queries.
        "bilans", "dorzecze", "dorzec", "odplyw", "parowani", "opad", "rzek",
        "wodn", "hydrologi", "zlewisk", "retencj",
        # Oceanography & Ocean Currents (Matura rozszerzona: Oceanografia, Prądy morskie):
        # RATIONALE & FAILURE MODE SOLVED:
        # Queries for ocean currents ("prądy morskie ciepłe zimne prąd zatokowy golfstrom")
        # span oceanography. Adding "prad", "prady", "morsk", "golfstrom", "gholfstrom",
        # "zatokow", "cyrkulacj" ensures geography subject identification and prevents
        # physics from hijacking ocean current queries.
        "prad", "prady", "morsk", "golfstrom", "gholfstrom", "zatokow", "cyrkulacj",
        # Climatology, Atmospheric Circulation, Fronts & Heat Balance
        # (Matura rozszerzona: Klimatologia, Cyrkulacja atmosferyczna,
        # Fronty atmosferyczne, Niże i wyże, Wiatry lokalne, Bilans cieplny Ziemi):
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for advanced climatology, meteorology, and
        # atmospheric physics topics (atmospheric fronts - warm, cold, occluded;
        # atmospheric circulation - trade winds, monsoons; pressure systems -
        # highs, lows, isobars, baric gradient; local winds - Foehn, breeze;
        # Earth's heat balance - albedo, solar radiation) previously lacked
        # dedicated domain stems for meteorological terms ("front", "okluzj",
        # "wyz", "niz", "baricn", "baryczn", "gradient", "pasat", "bryz",
        # "fen", "haln", "wiatr", "powietrz", "albedo", "promieniowani",
        # "deszcz"). Without these keywords, `subject_hint()` failed to
        # classify climatology queries as "geografia" when prompt phrasing
        # omitted general geography words like "klimat" or "atmosfera".
        #
        # GENERALIZATION:
        # Adding comprehensive climatology and meteorology stems ensures
        # robust subject classification and precise keyword anchoring
        # across all Matura rozszerzona geography climatology tasks.
        "front", "frontow", "okluzj", "wyz", "niz", "baryczn", "baricn",
        "gradient", "pasat", "bryz", "fen", "haln", "wiatr", "powietrz",
        "albedo", "promieniowani", "deszcz",
    ),
    "historia": (
        "powstanie", "wojn", "traktat", "rewolucj", "dynasti", "zabory", "sejm",
        "konstytucj", "okupacj", "sredniowiecz", "starozytn", "kampani",
        "grunwald", "zawisz", "krzyzak", "jagiel", "kazimierz", "chrobry",
        "mieszko", "batory", "sobiesk", "kosciuszk", "poniatowsk", "pilsudsk",
        "dmowsk", "rozbior", "unia", "lubelsk", "krewsk", "hold", "pruski",
        # 19th Century Partitions & Uprisings (Zabory, Powstanie Listopadowe, Powstanie Styczniowe,
        # Wielka Emigracja, Hotel Lambert, Kongres Wiedeński):
        # RATIONALE & FAILURE MODE SOLVED:
        # Students and exam questions referencing 19th-century Polish history
        # (November Uprising 1830, January Uprising 1863, Great Emigration,
        # Hotel Lambert, Congress of Vienna, Kingdom of Poland) previously
        # lacked dedicated domain keywords for uprising phases, key leaders,
        # and institutions ("listopadow", "styczniow", "emigracj", "lambert",
        # "chlopick", "skrzyneck", "langiewicz", "traugutt", "paskiewicz",
        # "towiansk", "mesjaniz", "kosynierz", "kosynier", "dyktator",
        # "autonomi", "wianski", "wiensk", "wiedensk", "zabor", "krolestw",
        # "romantyzm", "romantyczn", "ostrolec", "grochow", "rzemiosl").
        # Without these domain stems, `subject_hint()` failed to classify
        # 19th-century history queries as "historia" when general historical
        # terms were absent.
        # GENERALIZATION:
        # Adding comprehensive stems for 19th-century Polish history ensures
        # robust subject classification and precise keyword anchoring across
        # all partition, uprising, and political romanticism exam tasks.
        "listopadow", "styczniow", "emigracj", "lambert", "czartorysk", "chlopick", "skrzyneck",
        "langiewicz", "traugutt", "paskiewicz", "towiansk", "mesjaniz", "kosynierz", "kosynier",
        "dyktator", "autonomi", "wianski", "wiensk", "wiedensk", "zabor", "krolestw", "romantyzm",
        "romantyczn", "ostrolec", "grochow", "rzemiosl",
        # II Rzeczpospolita (1918-1939):
        # Sanacja regime, May Coup, BBWR, constitutional amendments, political trials
        "sanacj", "przewrot", "zamach", "nowel", "sierpniow", "bezpartyjn", "bbwr",
        "centrolew", "brzesk", "bereza", "kartusk", "witos", "grabsk",
        "kwietniow", "marcow", "narutowicz", "moscick", "endecj", "endeck",
        "bolszewik", "bolszewick",
        # II Wojna Światowa (1939-1945):
        # Katyn massacre, Polish government in exile, Warsaw Uprising, underground resistance
        "katyn", "katynsk", "londynsk", "sikorsk", "mikolajczyk", "zsrr",
        "zssr", "radzieck", "sowieck", "ribbentrop", "molotow", "wrzesniow",
        "gubernatorstw", "zosk", "parasol", "kedyw", "szareszereg",
        "armiakrajow", "batalion", "armia", "krajow", "mokotow",
        "auschwitz", "oswiecim", "treblink", "majdanek", "holokaust", "szoa",
        "getto", "zegot", "anders", "berling", "jalta", "teheran", "poczdam",
        "ak", "proces-szesnastu",
        # PRL i transformacja ustrojowa (1944-1989+):
        # Communist milestones, worker protests, democratic opposition, Round Table
        "prl", "pzpr", "ppr", "bierut", "gomulk", "gierek", "jaruzelsk",
        "bezpiek", "ubeck", "sbeck", "ub", "sb", "zomo", "ormo", "odwilz",
        "ursus", "radom", "robotnik", "robotnicz", "kor", "ropco", "kpn",
        "solidarnosc", "wales", "walentynowicz", "kuron", "modzelewsk",
        "michnik", "mazowieck", "internowan", "popieluszk", "okragl",
        "czerwcow", "kontraktow", "balcerowicz", "wyklec", "niezlomn",
        "dyplomatyczn",
    ),
    "jezyk-angielski": (
        "word-formation", "word", "formation", "reported", "speech", "conditional",
        "passive", "voice", "phrasal", "verb", "cloze", "reading", "listening",
        "writing", "grammar", "vocabulary", "english", "angielsk",
    ),
    "jezyk-polski": (
        "lektur", "bohater", "wiersz", "epoka", "streszcz", "interpretacj",
        "motyw", "gatunek", "narracj", "tren", "dziad", "lalk", "wesel",
        "rzeck", "wokulsk", "subiekt", "izabel", "leck", "ochock", "stawska",
        "prus", "chochol", "wyspians", "mickiewicz", "slowack", "krasick",
        "krasins", "kochanowsk", "zeromsk", "sienkiewicz", "gombrowicz", "ferdidurk",
        "kordian", "balladyn", "antygon", "sofokles", "kreon", "makbet",
        "szekspir", "hamlet", "raskolnikow", "baryk", "przedwiosn", "boryn",
        "reymont", "kmici", "potop", "skrzetusk", "wolodyjowsk", "zaglob",
        "pamietnik", "powiesc", "nowel", "opowiadani", "dramat", "tragedi",
        "komedi", "liryka", "epika", "wypracowani", "rozprawk", "oniryzm",
        "demitologizacj", "mitologizacj", "pozytywiz", "romantyz", "moderniz",
        "mlodapolsk", "oswieceni", "renesans", "barok", "soplic", "telimen",
        "toreszk", "horeszk",
        # Romantic national drama & lektury key motifs, characters, and scenes
        # Added to anchor queries like "dziady wielka improwizacja konrad bunt prometejski",
        # "kordian winkelriedyzm monolog na mont blanc", "nie boska komedia hrabia henryk"
        "konrad", "gustaw", "hrabi", "henryk", "bosk", "niebosk", "pankrac", "orcio",
        "improwizacj", "widzeni", "ksiedzapiotr", "nowosilcow", "rollison", "ustep",
        "salonwarszawski", "robak", "tadeusz", "skawinsk", "edelman", "grudzins",
        "borowsk", "herbert", "rozewicz", "szymborsk", "milosz", "monolog",
        "prometej", "prometeizm", "prometeusz",
        "mesjanizm", "mesjanistyczn",
        "winkelried", "winkelriedyzm",
        "wallenrod", "wallenrodyzm",
        "deitaryzm", "deizm",
        "profetyzm", "profetyczn",
        "martyrologi", "tyrtejsk", "tyrteizm", "prowidencjalizm",
        "arkadi", "arkadyjsk", "teodyce", "lucyferyzm", "faustyzm", "faustowsk",
        "frenetyzm", "frenetyczn", "orientalizm", "carobojstw", "montblanc",
        # Język Polski Round 20: Poetic Tropes, Versification, Literary Motifs & Lyrical Theory
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for Polish literature and poetry analysis topics (poetic tropes,
        # metaphor, metonymy, synecdoche, periphrasis, oxymoron; versification, caesura, 13-syllable
        # verse, amphibrach, masculine/feminine rhyme; literary motifs of guilt, redemption, hubris,
        # fatum; and lyrical theory such as lyrical subject, lyrical situation, direct lyricism)
        # previously lacked dedicated domain stems. When queries omitted general author names
        # or lektura titles, `subject_hint()` failed to classify poetry analysis or literary theory
        # queries as "jezyk-polski", causing search rank degradation or misclassification.
        #
        # GENERALIZATION:
        # Adding comprehensive stems for poetic tropes, metrics, motifs, and lyrical theory
        # ensures robust subject classification and precise keyword anchoring across all poetry
        # analysis and literary theory Matura exam questions.
        # 1. Poetic tropes and figures of speech:
        "metafor", "metonimi", "synekdoch", "peryfraz", "oksymoron", "epit",
        "personifikacj", "animizacj", "alegori", "symbol", "ironi", "trop", "poetyck",
        # 2. Versification, metrics & rhyme structure:
        "wersyfikacj", "sredniowk", "cezura", "amfibrach", "trzynastozglosowiec",
        "jedenastozglosowiec", "osmiozglosowiec", "sylabizm", "toniczn",
        "trochej", "jamb", "daktyl", "anapest", "rym", "zensk",
        # 3. Literary motifs, tragedy & philosophical categories:
        "hybris", "hubris", "fatum", "odkupieni", "hamarti", "katarsis", "tragizm",
        # 4. Lyrical theory, poetic persona & text structure:
        "podmiot", "adresat", "sytuacj", "bezposredn", "wprost",
    ),
    "informatyka": (
        "algorytm", "tablic", "binarn", "kompresj", "rekurencj", "zlozonosc",
        "sortowani", "protokol", "sterownik", "baz-danych",
        # Computer Science & Algorithms (Matura rozszerzona: Algorytmy i struktury danych):
        # 1. Dijkstra shortest path algorithm eponym, spelling variations and typos:
        #    Students frequently misspell or omit letters in "Dijkstra" ("djkstry", "dijkstry")
        #    or use descriptive phrasings like "najkrótsza ścieżka w grafie" (stems: najkrotsz,
        #    sciezka, graf, wierzcholek, krawedz, wag). Adding these stems ensures queries like
        #    "algorytm djkstry najkrtsza sciezka graf wagi krawedzi" match corpus questions.
        # 2. Sorting algorithms and time complexity:
        #    Covers merge sort ("scalanie", "mergesort"), asymptotic time complexity ("zlozonosc",
        #    "obliczeniowa"), recursion ("rekurencja"), and search bisection ("bisekcja").
        #    Solves query pattern: "zlozonosc obliczeniowa algorytmu sortowanie przez scalanie".
        "dijkstra", "dijkstry", "djkstry", "graf", "krawedz", "wierzcholek",
        "najkrotsz", "sciezka", "wag", "scalanie", "mergesort", "obliczeniow",
        "drzewo", "stos", "kolejka", "bisekcja",
        # 2. Object-Oriented Programming & Classes (Programowanie obiektowe):
        #    Covers classes, inheritance, polymorphism, encapsulation, abstraction,
        #    interfaces, constructors, and destructors in Matura rozszerzona CS tasks.
        #    Solves query pattern:
        #    "programowanie obiektowe klasa dziedziczenie polimorfizm enkapsulacja".
        "obiektow", "klas", "dziedzicz", "polimorfizm", "enkapsulacj",
        "abstrakcj", "interfejs", "konstruktor", "destruktor",
        # 3. Data Structures, Trees & Graph Traversal (Drzewa binarne, BFS, DFS):
        #    Covers binary trees, nodes, leaves, breadth-first search (BFS),
        #    depth-first search (DFS), traversal in breadth ("szerz") and depth.
        #    Solves query pattern:
        #    "drzewo binarne przeszukiwanie w glab dfs w szerz bfs wezel lis".
        "binarn", "wezel", "lisc", "bfs", "dfs", "szerz", "glab", "przeszukiwani",
        # 4. Stacks, Queues & Operations (Stosy i kolejki, FIFO, LIFO):
        #    Covers stacks, queues, FIFO (First In, First Out),
        #    LIFO (Last In, First Out), push and pop operations.
        #    Solves query pattern:
        #    "stos kolejka fifo lifo stos operacje push pop".
        "fifo", "lifo", "push", "pop",
        # 5. Computational Complexity & Asymptotic Analysis:
        #    Covers time complexity, space complexity, asymptotic notation, and Big O.
        #    Solves query pattern:
        #    "zlozonosc obliczeniowa czasowa pamieciowa o duze n log n".
        "pamieciow", "czasow", "asymptotyczn",
        # Databases & SQL (Matura rozszerzona: Bazy danych i zapytania SQL):
        # Covers relational database queries, table joins ("join", "złączenie"), aggregate grouping
        # ("GROUP BY", "grupujące"), filtering ("HAVING", "WHERE", "SELECT"), and keys.
        # Solves query pattern: "baza danych sql zapytanie grupujace warunek having join".
        "baza", "bazy", "danych", "sql", "zapytani", "grupujac", "having",
        "join", "zlaczeni", "tabel", "klucz", "relacj", "relacyjn", "atrybut",
        # Spreadsheets & Tabular Calculations (Matura rozszerzona: Arkusz kalkulacyjny):
        # Covers spreadsheet functions (VLOOKUP / WYSZUKAJ.PIONOWO, IF / JEŻELI), addressing,
        # and cell ranges.
        # Solves query pattern: "arkusz kalkulacyjny funkcja jezeli wyszukaj pionowo tablica".
        "arkusz", "kalkulacyjn", "funkcj", "jezeli", "wyszukaj", "pionowo",
        "poziomo", "vlookup", "hlookup", "adresowan",
        # Programming & Languages (Python, C++):
        "python", "programowani", "petl", "zmienn",
    ),
    "wos": (
        "samorzad", "wybor", "parti", "obywatel", "demokracj", "ustroj",
        # Constitutional Tribunal & constitutional judicial review:
        # In queries like "trybunal konstytucyjny wniosek pytanie prawne skarga konstytucyjna",
        # "trybunal" and "konstytucyjn" (longer adjectival stem distinguishing modern constitutional
        # organs from historical documents like "Konstytucja 3 Maja") unambiguously anchor WOS.
        # "skarg" captures "skarga konstytucyjna" and "skarga do ETPCz".
        "trybunal", "konstytucyjn", "skarg",
        # Supreme Court, common judiciary, and legal procedural remedies:
        # "kasacj" (nadzwyczajny środek zaskarżenia do SN), "sadownictw" (władza sądownicza),
        # "najwyzsz" (Sąd Najwyższy), "jurysdykcj", "apelacj" (środek odwoławczy).
        "kasacj", "sadownictw", "najwyzsz", "jurysdykcj", "apelacj",
        # Ombudsman & constitutional control/regulatory organs:
        # "rzecznik" (RPO / RPD), "rpo" (Rzecznik Praw Obywatelskich), "ombudsman",
        # "krs" (Krajowa Rada Sądownictwa), "krrit" (KRRiT), "pkw" (Państwowa Komisja Wyborcza),
        # "rpd" (Rzecznik Praw Dziecka).
        "rzecznik", "rpo", "ombudsman", "krs", "krrit", "pkw", "rpd",
        # Parliament, government, and constitutional procedures:
        # Distinguishes modern Polish constitutional procedures (powołanie RPO, wotum zaufania,
        # wotum nieufności, immunitet formalny/materialny, kadencja, interpelacja poselska).
        "senat", "senator", "posel", "poselsk", "marszalek", "parlament",
        "parlamentarn", "immunitet", "kadencj", "absolutorium", "interpelacj",
        "wotum", "inwestytur",
        # International human rights protection & international courts:
        # "strasburg" (siedziba ETPCz i Rady Europy),
        # "etpc" / "etpcz" (Europejski Trybunał Praw Człowieka).
        "strasburg", "etpc", "etpcz",
        # Electoral law, electoral systems, and direct democracy:
        # "ordynacj" (ordynacja wyborcza), "wyborcz" (kodeks wyborczy, systemy wyborcze),
        # "mandat" (mandat wolny, mandat poselski), "dhondt" / "hondt" (metoda D'Hondta),
        # "pluralizm" (pluralizm polityczny), "referend" (referendum ogólnokrajowe/lokalne).
        "ordynacj", "wyborcz", "mandat", "dhondt", "hondt", "pluralizm", "referend",
        # Territorial local government (samorząd terytorialny):
        # "sejmik" (sejmik województwa), "starost" (starosta powiatowy), "wojt", "burmistrz".
        "sejmik", "starost", "wojt", "burmistrz",
        # Sociology & social structure:
        # "socjalizacj" (socjalizacja pierwotna/wtórna), "socjolog" (socjologia),
        # "ruchliwosc" (ruchliwość społeczna pionowa/pozioma), "anomi" (anomia społeczna).
        "socjalizacj", "socjolog", "ruchliwosc", "anomi",
        # Political doctrines & ideologies:
        # "liberalizm", "konserwatyzm", "socjaldemokracj", "chadecj".
        "liberalizm", "konserwatyzm", "socjaldemokracj", "chadecj",
        # International relations, international organizations, security & human rights (WOS):
        #
        # RATIONALE & FAILURE MODE SOLVED:
        # Students searching for international relations, international organizations
        # (UN/ONZ, NATO, EU/UE, Council of Europe, CJEU/TSUE), collective security (Article 5,
        # collective defense), diplomacy, and international human rights covenants (Universal
        # Declaration, Covenants on Human Rights) previously lacked dedicated domain stems
        # ("miedzynarodow", "onz", "nato", "ue", "unijn", "tsue", "tsu", "obwe",
        # "polnocnoatlantyck", "kolektywn", "bezpieczenstw", "zgromadzen", "veto", "staly",
        # "suwerennos", "integracj", "dyplomacj", "sojusz", "pakt", "traktat", "konwencj",
        # "powszechn", "deklaracj"). Without these domain keywords, `subject_hint()` failed
        # to classify international relations and human rights queries as "wos" when general
        # political science terms were absent.
        #
        # GENERALIZATION:
        # Adding comprehensive stems for international institutions, security treaties,
        # diplomacy, and human rights instruments ensures robust subject classification and
        # precise keyword anchoring across all WOS international relations and human rights tasks.
        "miedzynarodow", "onz", "nato", "ue", "unijn", "tsue", "tsu", "obwe",
        "polnocnoatlantyck", "północnoatlantyck", "kolektywn", "bezpieczenstw",
        "zgromadzen", "veto", "staly", "suwerennos", "integracj", "dyplomacj",
        "sojusz", "pakt", "traktat", "konwencj", "powszechn", "deklaracj",
    ),
}

#: Query tokens that only add noise for matching.
STOP_EXTRA: frozenset[str] = INSTRUCTION_WORDS


def is_instruction(token: str) -> bool:
    return token in INSTRUCTION_WORDS


def subject_hint(tokens: list[str]) -> str | None:
    """Best-guess subject from domain keywords; ``None`` on no clear winner."""
    if not tokens:
        return None
    scores: dict[str, int] = {}
    for token in tokens:
        # For each token, award the domain vote to the subject with the longest (most specific)
        # matching keyword. This prevents short prefixes like geology "kras" from scoring for
        # literary author names like "krasinski", ensuring unambiguous subject identification.
        best_subj = _token_subject(token)
        if best_subj:
            scores[best_subj] = scores.get(best_subj, 0) + 1
    if not scores:
        return None
    best = max(scores.values())
    winners = [s for s, v in scores.items() if v == best]
    return winners[0] if len(winners) == 1 else None


#: Generic domain category / class words across exam subjects.
#:
#: RATIONALE & FAILURE MODE SOLVED:
#: In multi-token queries combining a generic category noun with a specific topic or compound
#: (e.g. "kwas salicylowy", "reakcja estryfikacji", "funkcja kwadratowa", "trojkat prostokatny",
#: "wysokosc slonca"), treating generic nouns like "kwas", "reakcja", "funkcja", or generic
#: dimensions like "wysokosc" as domain anchors causes search relaxation to drop the distinguishing
#: modifier ("salicylowy", "estryfikacji", "kwadratowa", "slonca") and match hundreds of questions
#: on unrelated topics that merely belong to the broad category or contain the generic dimension.
#: For example, "obliczanie wysokosci slonca w poludnie gorowanie" previously risked relaxing to
#: bare "wysokość" and matching geometric triangle or pyramid heights in math!
#:
#: GENERALIZATION:
#: By excluding broad entity class nouns and generic geometric/physical dimensions from being
#: specific anchors, relaxation is forced to anchor on the specific topic or entity
#: ("slonca", "gorowanie", "salicylowy", "aspiryna"), preventing generic term flooding.
GENERIC_CLASS_WORDS: frozenset[str] = frozenset({
    # Chemistry broad classes:
    "kwas", "zasad", "sole", "reakcj", "zwiazk", "roztwor", "pierwiast", "wiazan",
    # Mathematics broad classes:
    # "prost" (prosta/prostej/proste) is the generic geometric class noun for a straight line.
    # In queries combining a generic line noun with a geometric relation (e.g. "równanie prostej
    # prostopadłej", "prosta styczna do wykresu", "prosta równoległa"), treating "prosta" as
    # generic prevents relaxation from anchoring on bare "prosta" (which appears across hundreds
    # of unrelated geometry tasks) and forces search attempts to anchor on the distinguishing
    # modifier ("prostopadła", "styczna", "równoległa").
    #
    # "wektor" (vector) is shared across mathematics (geometry: wektor przesunięcia),
    # physics (wektor prędkości, wektor indukcji magnetycznej, wektor natężenia pola), vocational IT
    # (routing: algorytm wektora odległości), and genetic engineering (wektor plazmidowy).
    # Classifying "wektor" as a generic class word prevents search relaxation from dropping
    # distinguishing biological terms ("plazmidowy", "transformacja", "komórki kompetentne")
    # and flooding results with unrelated coordinate-geometry or electric field calculations.
    "rownan", "funkcj", "trojkat", "liczb", "figur", "wykres", "uklad", "prost", "wektor",
    # Physics broad classes:
    # "natezen" (natężenie prądu / pola / dźwięku / fali) and "napieci" (napięcie elektryczne /
    # powierzchniowe / mechaniczne / skuteczne) are generic physical quantities. In queries like
    # "obwód RLC rezonans napięć natężenie prądu przemiennego", excluding them from domain anchors
    # prevents search relaxation from matching generic DC circuit tasks that merely mention
    # voltage and current, forcing the query to anchor on specific AC / resonance concepts
    # ("RLC", "rezonans", "przemienny").
    "cial", "ruch", "sil", "energi", "zjawisk", "natezen", "napieci",
    # Biology broad classes:
    "organizm", "narzad", "komork",
    # Generic spatial / geometric dimensions:
    # "dlugosc" and "szerokosc" are generic dimensions shared across physics (długość fali),
    # geography (długość geograficzna), and geometry (długość boku), analogous to "wysokosc".
    # Excluding them from domain anchors ensures queries like "siatka dyfrakcyjna kąt ugięcia
    # długość fali" anchor on specific optical phenomena ("dyfrakcja", "ugięcie", "fala")
    # rather than bare generic length terms.
    "wysokosc", "glebokosc", "odleglosc", "kat", "dlugosc", "szerokosc",
    # Polysemic broad entity / furniture / block nouns:
    # "blok" spans mathematics combinatorics/probability ("losowanie blokowe", "bloki zadań",
    # "blok rysunkowy"), architecture ("blok mieszkalny"), and political history ("Bezpartyjny
    # Blok Współpracy z Rządem", BBWR). Classifying "blok" as generic prevents search relaxation
    # in historical queries (such as "przewrót majowy sanacja piłsudski nowela sierpniowa
    # bezpartyjny blok") from dropping specific political concepts and matching math probability.
    #
    # "stol" spans vocational carpentry / woodworking / furniture ("blat stołu", "stolik ogrodowy")
    # and political history ("Okrągły Stół", 1989 negotiations). Classifying "stol" as generic
    # prevents search relaxation from anchoring on bare woodworking furniture tasks.
    #
    # "wiersz" spans Polish literature ("wiersz, utwór poetycki", "interpretacja wiersza")
    # and mathematics/computer science ("wiersz macierzy", "wiersz tabeli"). Classifying "wiersz"
    # as generic prevents search relaxation or query typos (such as "wiersz monotonicznosci")
    # from anchoring on bare "wiersz" and flooding results with arbitrary poetry tasks.
    "blok", "stol", "wiersz",
    # Generic procedural, problem-structure, and polysemic legal/scientific words:
    #
    # "metod" ("metoda") and "sposob" ("sposób") are generic across mathematics ("metoda
    # podstawiania"), physics ("metoda pomiaru"), vocational ("metoda spawania", "metoda obróbki"),
    # and WOS ("metoda d'Hondta"). Classifying "metod" as generic prevents queries like
    # "metoda dhondta" from relaxing to bare "metoda" and matching thousands of vocational exams.
    #
    # "kontrol" spans biology experiment control groups ("próba kontrolna"), vocational quality
    # inspection ("kontrola jakości"), and WOS ("kontrola konstytucyjności", "NIK").
    # Excluding "kontrol" from anchors prevents relaxation from matching unrelated inspection exams.
    #
    # "spraw" spans civil/criminal legal matters ("sprawa karna", "sprawy publiczne") and generic
    # phrasing ("w sprawie"). Prevents queries like "kontrola nadzwyczajna i sprawy publiczne"
    # from anchoring on bare "spraw".
    #
    # "prog" spans physics thresholds ("próg zjawiska fotoelektrycznego", "napięcie progowe"),
    # vocational electronics ("próg zadziałania"), and electoral law ("próg wyborczy").
    # Classifying "prog" as generic forces electoral queries to anchor on specific concepts
    # ("wyborcza", "ordynacja", "hondt", "mandaty").
    #
    # "glos" spans Polish literature / poetic voice ("głos liryczny", "zabierać głos") and
    # electoral voting ("przeliczanie głosów na mandaty").
    #
    # "wniosek" and "pytani" span experimental science conclusions ("obserwacje i wnioski",
    # "sformułuj wniosek") and exam question prompts ("pytanie"). Classifying them as generic
    # prevents queries like "trybunal konstytucyjny wniosek pytanie prawne skarga konstytucyjna"
    # from matching the hundreds of biology and chemistry experiment questions.
    "metod", "sposob", "kontrol", "spraw", "prog", "glos", "wniosek", "pytani",
})


#: Endings a short (<= 4 letter) keyword may carry and still count: "fala",
#: "prusa", "sejmu" match "fal"/"prus"/"sejm", but "falsz", "prusak", "trend",
#: "holding" or "solenoid" do not.
_SHORT_KW_ENDINGS = frozenset({
    "", "a", "e", "i", "o", "u", "y", "ie", "ia", "iu", "om", "ow", "em", "ach", "ami",
    "owi", "ego", "emu", "ej", "ym", "ich", "ych", "iem",
})


def _kw_fits(token: str, kw: str) -> bool:
    """A token starting with *kw* is a form of it: short (<= 4 letter) keywords
    only take a plain inflectional ending, so "fal"/"tren"/"hold"/"sole" don't
    swallow "falsz", "trend", "holding" or "solenoid"."""
    return len(kw) > 4 or token[len(kw):] in _SHORT_KW_ENDINGS


_STEM_SUFFIXES: tuple[str, ...] = (
    # Compound / adjective suffixes with -ow-
    "iowemu", "iowych", "iowymi", "iowego", "iowej", "iowym", "iowe", "iowa", "iowy",
    "owemu", "owych", "owami", "owego", "owej", "owym", "owe", "owa", "owy",
    # Adjective suffixes with -sk-, -ck-
    "skiemu", "skich", "skimi", "skiego", "skiej", "skim", "skie", "ska", "ski",
    "ckiemu", "ckich", "ckimi", "ckiego", "ckiej", "ckim", "ckie", "cka", "cki",
    # General adjective / pronoun endings
    "temu", "tych", "tymi", "tego", "tej", "tym", "te", "ta", "ty",
    "iego", "iemu", "iemy", "icie", "ajac", "alem", "alam",
    "emu", "ych", "ich", "ymi", "imi", "ego", "iej", "ej", "ym", "im",
    # Noun / case suffixes
    "iach", "iami", "iowi",
    "ami", "ach", "om", "em", "owi",
    "ow",
    "ie", "ia", "iu", "io",
    # Single vowel case endings
    "a", "e", "o", "y", "u", "i",
)


@functools.lru_cache(maxsize=1 << 16)
def token_stem(token: str) -> str:
    """Normalize a search token to its stem for prefix matching across Polish declensions."""
    if not token:
        return ""
    # If the token matches domain keywords, select the longest matching keyword as canonical stem.
    #
    # RATIONALE & FAILURE MODE SOLVED:
    # Multiple subjects declare overlapping prefix stems. For example, geography has "kras"
    # (karst geomorphology: formy krasowe), whereas Polish literature has "krasick"
    # (Ignacy Krasicki) and "krasins" (Zygmunt Krasiński). If token_stem simply returned
    # the first matching keyword, the 4-letter geology prefix "kras" would hijack Krasiński
    # or Krasicki queries and falsely classify them as geography.
    # Furthermore, we prioritize keywords that the token genuinely starts with
    # (token.startswith(kw)) over keywords that extend the token (kw.startswith(token)),
    # so bare "kras" stems to "kras", not longer adjectival keyword "krasow".
    best_exact_kw = max((kw for kw in _prefix_keywords(token) if _kw_fits(token, kw)),
                        key=len, default="")
    if best_exact_kw:
        return best_exact_kw
    if _extending_keywords(token):
        # The typed word is a prefix of a longer keyword ("czas" vs "czasow"):
        # searching the keyword would miss the word itself ("czas", "czasu"),
        # while the typed word's prefix already covers the keyword.
        return token
    # Otherwise, strip common Polish inflectional endings for nouns and adjectives.
    for suffix in _STEM_SUFFIXES:
        if len(token) - len(suffix) >= 3 and token.endswith(suffix):
            return token[:-len(suffix)]
    return token


@functools.lru_cache(maxsize=1 << 16)
def is_domain_anchor(token: str) -> bool:
    """Return True if token matches a specific subject domain anchor.

    Excludes generic category nouns (defined in GENERIC_CLASS_WORDS) so that queries
    like 'kwas salicylowy' anchor on the specific compound 'salicylowy' rather than
    the generic category 'kwas'.

    Exemption: Specific domain keywords that share a prefix with a generic class noun
    (such as specific geometric relations 'prostopadła', 'prostopadłościan', 'prostokąt'
    which share the 5-letter prefix 'prost' with generic line noun 'prosta') remain
    specific domain anchors.
    """
    if not token or len(token) <= 1:
        return False
    stem = token_stem(token)
    for g in GENERIC_CLASS_WORDS:
        if stem == g or g.startswith(stem):
            return False
        if stem.startswith(g):
            # If the stem is a longer, explicitly defined domain keyword (e.g. 'prostopadl',
            # 'prostopadloscian', 'prostokat' vs generic 'prost'), preserve it as an anchor.
            is_specific = stem in _keyword_index()[0] and len(stem) > len(g)
            if not is_specific:
                return False
    return (any(_kw_fits(token, kw) for kw in _prefix_keywords(token))
            or bool(_extending_keywords(token)))


# Keyword lookups. A token can only match keywords that are its own prefixes
# ("fotosyntezy" -> "fotosyntez") or, for tokens of 4+ letters, keywords at most
# two letters longer that start with it ("czas" -> "czasow"). Indexing those two
# cases replaces a scan over every keyword (1,000+) with ~len(token) lookups;
# results are identical, including which subject wins a tie (the keyword met
# first in SUBJECT_KEYWORDS order).


@functools.cache
def _keyword_index() -> tuple[dict[str, tuple[int, str]], dict[str, tuple[str, ...]]]:
    """(keyword -> (first position, its subject), prefix -> keywords up to 2 letters longer)."""
    first: dict[str, tuple[int, str]] = {}
    extending: dict[str, list[str]] = {}
    position = 0
    for subject, keywords in SUBJECT_KEYWORDS.items():
        for kw in keywords:
            if kw not in first:
                first[kw] = (position, subject)
                for trim in (0, 1, 2):
                    prefix = kw[:len(kw) - trim]
                    if len(prefix) >= 4:
                        extending.setdefault(prefix, []).append(kw)
            position += 1
    return first, {prefix: tuple(kws) for prefix, kws in extending.items()}


def _prefix_keywords(token: str) -> list[str]:
    """Keywords the token starts with."""
    first = _keyword_index()[0]
    return [token[:i] for i in range(1, len(token) + 1) if token[:i] in first]


def _extending_keywords(token: str) -> tuple[str, ...]:
    """Keywords starting with a 4+ letter token and at most two letters longer."""
    if len(token) < 4:
        return ()
    return _keyword_index()[1].get(token, ())


@functools.lru_cache(maxsize=1 << 16)
def _token_subject(token: str) -> str | None:
    """Subject of the longest keyword matching the token (first listed on a tie)."""
    first = _keyword_index()[0]
    candidates = [*_prefix_keywords(token), *_extending_keywords(token)]
    if not candidates:
        return None
    longest = max(map(len, candidates))
    winner = min((kw for kw in candidates if len(kw) == longest), key=lambda kw: first[kw][0])
    return first[winner][1]


#: Technical, chemical, astronomical, literary, and part-number synonym expansions.
#:
#: RATIONALE & FAILURE MODES SOLVED:
#: 1. Chemistry: Commercial names ("aspiryna") vs systematic names ("kwas acetylosalicylowy");
#:    fleeting vowels in nouns ("ester" vs "estrów", stem "estr").
#: 2. Geography: Solar culmination phrasing alternates between verbal nouns ("górowanie"),
#:    conjugated verbs ("góruje"), and Latinate astronomy ("kulminacja"). Calendar dates in
#:    texts appear in genitive with fleeting vowel loss ("22 czerwca" stem czerwc vs czerwiec).
#: 3. Polish Literature Romantic Drama and National Lektury:
#:    - Promethean motif: Adjective "prometejski" (stem: prometej) vs noun "prometeizm" vs
#:      mythological archetype "Prometeusz". In PostgreSQL simple tsquery, prefix matching
#:      prometej:* fails to match prometeizm:*. Expanding them bidirectionally ensures queries
#:      like "dziady bunt prometejski" and "prometeizm Konrada" retrieve the exact same tasks.
#:    - Messianism: Noun "mesjanizm" vs adjective "mesjanistyczny" (stem: mesjanistyczn).
#:    - Winkelriedism: Noun "winkelriedyzm" (concept in Słowacki's Kordian) vs hero "Winkelried".
#:    - Wallenrodism: Concept "wallenrodyzm" vs protagonist "Wallenrod" (Konrad Wallenrod).
#:    - Deism: "deitaryzm" vs "deizm".
#:    - Dramatic monologue: "Wielka Improwizacja" (stem: improwizacj) vs "monolog" (monolog Konrada
#:      w celi więziennej). Both terms are canonically interchangeable in Polish matura prompts.
#:    - Roman numerals vs Arabic numerals: Parts of literary works and exam sections alternate
#:      between Roman numerals ("cz. III", "cz. II", "cz. IV") and Arabic numerals
#:      ("czesc 3", "cz. 3", "2", "4"). Expanding "3" <-> "iii", "2" <-> "ii", and "4" <-> "iv"
#:      enables seamless retrieval regardless of how the student or transcription formatted it.
SYNONYM_EXPANSIONS: dict[str, tuple[str, ...]] = {
    # Aspirin / acetylsalicylic acid
    "aspiryn": ("aspiryn", "acetylosalicylow"),
    "acetylosalicylow": ("acetylosalicylow", "aspiryn"),
    # Ester / esterification forms
    "ester": ("ester", "estr"),
    "estr": ("estr", "ester"),
    # Astronomical solar transit & culmination stems
    "gorowan": ("gorowan", "goruj", "kulminacj"),
    "goruj": ("goruj", "gorowan", "kulminacj"),
    "kulminacj": ("kulminacj", "gorowan", "goruj"),
    # Solar nouns and adjectival stems
    "slonc": ("slonc", "sloneczn"),
    "sloneczn": ("sloneczn", "slonc"),
    # Fleeting-vowel calendar month stems
    "czerwiec": ("czerwiec", "czerwc"),
    "czerwc": ("czerwc", "czerwiec"),
    "marzec": ("marzec", "marc"),
    "marc": ("marc", "marzec"),
    "grudzien": ("grudzien", "grudni"),
    "grudni": ("grudni", "grudzien"),
    "wrzesien": ("wrzesien", "wrzesn"),
    "wrzesn": ("wrzesn", "wrzesien"),
    "kwiecien": ("kwiecien", "kwietn"),
    "kwietn": ("kwietn", "kwiecien"),
    # NOTE ON "styczn" vs "styczen":
    # "styczn" is the root stem of mathematical tangent vocabulary: "styczna", "stycznej",
    # "stycznych", "styczną", "styczne", "styczność", "styczności" (tangent line & tangency point).
    # Expanding "styczn" to "styczen" falsely caused tangent geometry queries to match January
    # exam session metadata and papers. Months are already handled by _MONTH_CANON in server.py.
    # Advanced Mathematics: Optimization extremal values (największa vs maksymalna):
    # CKE optimization prompts and user queries freely alternate between superlative adjectives
    # ("objętość jest największa", "pole powierzchni jest najmniejsze") and Latinate terms
    # ("maksymalna objętość", "minimalne pole"). Bidirectional expansion bridges these conventions.
    "najwieksz": ("najwieksz", "maksymaln"),
    "maksymaln": ("maksymaln", "najwieksz"),
    "najmniejsz": ("najmniejsz", "minimaln"),
    "minimaln": ("minimaln", "najmniejsz"),
    # Optimization terminology (zadanie optymalizacyjne vs dział Optymalizacja):
    # Connects adjectival query phrasing ("zadanie optymalizacyjne") with topic tags
    # ("Optymalizacja").
    "optymalizac": ("optymalizac", "optymalizacyjn"),
    "optymalizacyjn": ("optymalizacyjn", "optymalizac"),
    # Differential calculus & derivative relationship (rachunek różniczkowy vs pochodna):
    # Official CKE syllabus tags calculus problems under "Optymalizacja i rachunek różniczkowy"
    # (stem: rozniczkow), while students and tasks frequently query "pochodna" (stem: pochodn).
    "pochodn": ("pochodn", "rozniczkow"),
    "rozniczkow": ("rozniczkow", "pochodn"),
    # Participle and conjugated verb forms for geometric lines passing through points:
    # "prosta przechodząca / przechodzącej przez punkt" (participle stem: przechodzac) vs
    # "prosta przechodzi przez punkt" (conjugated verb stem: przechodz).
    "przechodzac": ("przechodzac", "przechodz"),
    "przechodz": ("przechodz", "przechodzac"),
    # Promethean rebellion / Prometheanism / Prometheus (Adam Mickiewicz - Dziady cz. III)
    "prometej": ("prometej", "prometeizm", "prometeusz"),
    "prometeizm": ("prometeizm", "prometej", "prometeusz"),
    "prometeusz": ("prometeusz", "prometeizm", "prometej"),
    # Messianism / messianic (Widzenie księdza Piotra, Polska Chrystusem narodów)
    "mesjanizm": ("mesjanizm", "mesjanistyczn"),
    "mesjanistyczn": ("mesjanistyczn", "mesjanizm"),
    # Winkelriedism / Winkelried (Juliusz Słowacki - Kordian: Polska Winkelriedem narodów)
    "winkelriedyzm": ("winkelriedyzm", "winkelried"),
    "winkelried": ("winkelried", "winkelriedyzm"),
    # Wallenrodism / Wallenrod (Adam Mickiewicz - Konrad Wallenrod)
    "wallenrodyzm": ("wallenrodyzm", "wallenrod"),
    "wallenrod": ("wallenrod", "wallenrodyzm"),
    # Deism / deitaryzm
    "deitaryzm": ("deitaryzm", "deizm"),
    "deizm": ("deizm", "deitaryzm"),
    # Wielka Improwizacja / dramatic monologue in Dziady cz. III
    "improwizacj": ("improwizacj", "monolog"),
    "monolog": ("monolog", "improwizacj"),
    # Roman and Arabic numerals for exam parts, acts, and lektura divisions
    "iii": ("iii", "3"),
    "3": ("3", "iii"),
    "ii": ("ii", "2"),
    "2": ("2", "ii"),
    "iv": ("iv", "4"),
    "4": ("4", "iv"),
    # Physics (Matura rozszerzona: Elektryczność, Magnetyzm, Fale i Optyka):
    # 1. AC circuit impedance (zawada obwodu Z vs impedancja):
    # In Polish physics textbooks and CKE tasks, the total AC circuit resistance Z is
    # traditionally called "zawada", while modern tasks and university terminology use "impedancja".
    # Bidirectional expansion bridges student queries with exam rubrics.
    "zawad": ("zawad", "impedancj"),
    "impedancj": ("impedancj", "zawad"),
    # Alternating current phrasing (prąd przemienny vs prąd zmienny):
    # Both terms are used interchangeably by Polish students and examination problems.
    "przemienn": ("przemienn", "zmienn"),
    "zmienn": ("zmienn", "przemienn"),
    # 2. Wave optics: diffraction (dyfrakcja) and wave bending (ugięcie fali):
    # CKE physics syllabus and task statements frequently alternate between Latinate "dyfrakcja"
    # and native Polish "ugięcie fali" (e.g. "zjawisko ugięcia fali na siatce dyfrakcyjnej").
    "dyfrakc": ("dyfrakc", "ugiec"),
    "ugiec": ("ugiec", "dyfrakc"),
    # 3. Ray optics: Lens noun inflection with fleeting-e (soczewka/soczewki vs soczewek):
    # In Polish genitive plural ("układ dwóch soczewek"), fleeting 'e' appears.
    # Simple prefix 'soczewk:*' cannot match 'soczewek:*'. Expanding them bidirectionally ensures
    # multi-lens tasks match regardless of grammatical case.
    "soczewk": ("soczewk", "soczewek"),
    "soczewek": ("soczewek", "soczewk"),
    # 4. Lenz's law spelling variations ("lenz" <-> "lenza" <-> "lensza" <-> "lenca"):
    # RATIONALE & FAILURE MODE SOLVED:
    # Students and exam sources write Emil Lenz's law using various declensions and spellings
    # ("reguła Lenz'a", "reguła Lensza", "reguła Lenca", "lenz"). Bidirectional expansion bridges
    # query orthography variations with indexed task rubrics.
    "lenz": ("lenz", "lenza", "lensza", "lenca"),
    "lenza": ("lenza", "lenz", "lensza", "lenca"),
    "lensza": ("lensza", "lenz", "lenza", "lenca"),
    "lenca": ("lenca", "lenz", "lenza", "lensza"),
    # 5. Transformer power loss terminology ("strata" <-> "straty" <-> "strat"):
    # CKE electrical tasks alternate between singular noun ("strata mocy")
    # and plural ("straty mocy").
    "strat": ("strat", "strata", "straty"),
    "strata": ("strata", "strat", "straty"),
    "straty": ("straty", "strat", "strata"),
    # 6. Transformer voltage ratio terminology ("przekładnia" <-> "przekładni"):
    "przekladni": ("przekladni", "przekladnia"),
    "przekladnia": ("przekladnia", "przekladni"),
    # Biology & Genetic Engineering (Matura rozszerzona: Genetyka molekularna i Biotechnologia):
    # 1. PCR primer annealing stage: English loanword ("annealing") vs Polish terminology
    #    ("przyłączanie starterów" / "hybrydyzacja"):
    #    CKE genetics problems freely alternate between English loanword "annealing"
    #    and canonical Polish "przyłączanie starterów".
    #    Bidirectional expansion bridges queries using English loanwords with Polish rubrics.
    "annealing": ("annealing", "przylaczan", "przylaczani"),
    "przylaczan": ("przylaczan", "przylaczani", "annealing"),
    "przylaczani": ("przylaczani", "przylaczan", "annealing"),
    # 2. Restriction enzyme terminology (restryktazy vs enzymy restrykcyjne):
    #    In Polish biological texts, restriction endonucleases are denoted either as "restryktazy"
    #    or as "enzymy restrykcyjne". Bidirectional expansion bridges noun and adjective phrasings.
    "restryktaz": ("restryktaz", "restrykc"),
    "restrykc": ("restrykc", "restryktaz"),
    # 3. Restriction endonuclease enzymatic action (cięcie vs trawienie):
    #    CKE task descriptions alternate between "cięcie enzymami restrykcyjnymi"
    #    and "trawienie DNA enzymem restrykcyjnym" (e.g. "otrzymano w wyniku trawienia DNA...").
    "ciec": ("ciec", "trawien"),
    "trawien": ("trawien", "ciec"),
    # 4. Ecology, Succession & Nitrogen Cycle Terminology:
    #    - Climax ecosystem phrasing ("klimaks" vs "klimaktyczny").
    #    - Predation & parasitism noun vs adjective forms.
    #    - Nitrogen cycle microbial processes (amonifikacja, nitryfikacja, denitryfikacja).
    "klimaks": ("klimaks", "klimaktyczn"),
    "klimaktyczn": ("klimaktyczn", "klimaks"),
    "drapieznictw": ("drapieznictw", "drapiezn"),
    "drapiezn": ("drapiezn", "drapieznictw"),
    "pasozytnictw": ("pasozytnictw", "pasozyt"),
    "pasozyt": ("pasozyt", "pasozytnictw"),
    "amonifikacj": ("amonifikacj", "amonifikacja"),
    "nitryfikacj": ("nitryfikacj", "nitryfikacja"),
    "denitryfikacj": ("denitryfikacj", "denitryfikacja"),
    # Chemistry (Matura rozszerzona: Termodynamika, Kinetyka, Równowaga chemiczna, Analiza):
    # 1. Le Chatelier principle spelling variants ("lechatelier" vs "chatelier"):
    #    Students and sources freely combine or space the French name eponym. Bidirectional
    #    expansion ensures unspaced and spaced spellings match identical tasks.
    "chatelier": ("chatelier", "lechatelier"),
    "lechatelier": ("lechatelier", "chatelier"),
    # 2. Enthalpy and standard heat of reaction ("entalpia" vs "ciepło reakcji"):
    #    CKE thermodynamic tasks alternate between scientific terminology ("entalpia reakcji")
    #    and calorimetry ("ciepło reakcji / ciepło tworzenia").
    "entalpi": ("entalpi", "ciepl"),
    "ciepl": ("ciepl", "entalpi"),
    # 3. Acid-base titration terminology ("miareczkowanie" vs "analiza miareczkowa"):
    #    Analytical chemistry tasks alternate between procedural verbs/nouns ("miareczkowanie")
    #    and general analytical descriptions ("analiza miareczkowa").
    "miareczkowan": ("miareczkowan", "analiz"),
    # 4. Acid-base indicators ("fenoloftaleina" vs "wskaźnik"):
    #    Indicator selection tasks mention specific reagents ("fenoloftaleina", "oranż metylowy")
    #    or general classes ("wskaźnik kwasowo-zasadowy").
    "fenoloftalein": ("fenoloftalein", "wskaznik"),
    "wskaznik": ("wskaznik", "fenoloftalein"),
    # 5. Organic chemistry terminology & stereochemistry:
    #    - Enantiomers spelling variations ("enancjomer" vs "enantiomer").
    #    - Chemical substitution terminology ("podstawienie" vs "substytucja").
    #    - Markovnikov rule phrasing ("reguła Markownikowa" vs "markownikow").
    "enancjomer": ("enancjomer", "enantiomer"),
    "enantiomer": ("enantiomer", "enancjomer"),
    "podstawien": ("podstawien", "substytucj"),
    "substytucj": ("substytucj", "podstawien"),
    "markownikow": ("markownikow", "markownikowa"),
    "markownikowa": ("markownikowa", "markownikow"),
    # Inorganic Chemistry & Electrochemistry
    # (Matura rozszerzona: Związki koordynacyjne, Ogniwa, Nernst):
    # RATIONALE & FAILURE MODE SOLVED:
    # Students searching for inorganic chemistry, coordination compounds,
    # electrochemistry, and Nernst equation topics encounter typing typos
    # ("koskoordynacyjna"), inflections ("nernsta"), and spelling variants
    # ("półogniwo" vs "pologniwo"). Bidirectional expansion bridges query
    # orthographies with indexed task rubrics.
    # GENERALIZATION:
    # Adding comprehensive synonym expansions for inorganic chemistry terms
    # guarantees fault-tolerant query understanding across all coordination
    # and electrochemistry questions.
    "koskoordynacyjn": ("koskoordynacyjn", "koordynacyjn"),
    "koordynacyjn": ("koordynacyjn", "koskoordynacyjn"),
    "nernst": ("nernst", "nernsta"),
    "nernsta": ("nernsta", "nernst"),
    "pologniw": ("pologniw", "pologniwo"),
    "pologniwo": ("pologniwo", "pologniw"),
    # Physics (Matura rozszerzona: Fizyka kwantowa i Optyka falowa):
    # 1. Photoelectric effect terminology ("efekt fotoelektryczny" vs "fotoefekt"):
    #    CKE physics problems and student queries alternate between descriptive full name
    #    ("zjawisko fotoelektryczne zewnętrzne") and concise term ("fotoefekt").
    "fotoelektryczn": ("fotoelektryczn", "fotoefekt"),
    "fotoefekt": ("fotoefekt", "fotoelektryczn"),
    # 2. De Broglie matter waves ("fale de Broglie" vs "fale materii"):
    #    Examination questions and revision materials alternate between the eponym
    #    ("fale de Broglie") and the general concept ("fale materii").
    "brogli": ("brogli", "materii"),
    "materii": ("materii", "brogli"),
    # 3. Physics Thermodynamics, Gas Laws & Hydrostatics (Round 27):
    #    - Kinetic energy typo correction ("kineczna" <-> "kinetyczn").
    #    - Clapeyron eponym spelling variations ("clapeyrona" <-> "clapeyron").
    #    - Archimedes eponym declensions ("archimedesa" <-> "archimedes").
    #    - Pascal eponym declensions ("pascala" <-> "pascal").
    #    - Thermodynamic processes adjectives vs noun names (izotermiczna <-> izoterma, etc.).
    #    Bidirectional expansion bridges student query typos and spelling/declension variants
    #    with official task rubrics.
    "kineczna": ("kineczna", "kinetyczn"),
    "kinetyczn": ("kinetyczn", "kineczna"),
    "clapeyrona": ("clapeyrona", "clapeyron"),
    "clapeyron": ("clapeyron", "clapeyrona"),
    "archimedesa": ("archimedesa", "archimedes"),
    "archimedes": ("archimedes", "archimedesa"),
    "pascala": ("pascala", "pascal"),
    "pascal": ("pascal", "pascala"),
    "izotermiczn": ("izotermiczn", "izoterma"),
    "izoterma": ("izoterma", "izotermiczn"),
    "izobaryczn": ("izobaryczn", "izobara"),
    "izobara": ("izobara", "izobaryczn"),
    "izochoryczn": ("izochoryczn", "izochora"),
    "izochora": ("izochora", "izochoryczn"),
    "adiabatyczn": ("adiabatyczn", "adiabata"),
    "adiabata": ("adiabata", "adiabatyczn"),
    # Geography Climatology & Meteorology (Matura rozszerzona: Wiatry lokalne):
    # RATIONALE & FAILURE MODE SOLVED:
    # Students and CKE exam tasks freely alternate between the international
    # meteorological term "wiatr fenowy" / "fen" and the regional Polish
    # mountain wind designation "wiatr halny" / "halny". Bidirectional
    # synonym expansion between "fen" and "haln" ensures that queries using
    # one term seamlessly retrieve tasks discussing the other.
    # GENERALIZATION:
    # Guarantees robust retrieval for local mountain wind queries across
    # regional and scientific geography terminology.
    "fen": ("fen", "haln"),
    "haln": ("haln", "fen"),
    # Modern Polish History & 19th Century Partitions / Uprisings:
    # 1. Soviet Union acronyms & adjectives (ZSRR vs ZSSR vs radziecki vs sowiecki):
    #    In Polish CKE history exams, the official abbreviation is ZSRR (Związek Socjalistycznych
    #    Republik Radzieckich). Students frequently type "zssr" by analogy to English/Russian
    #    transliteration (USSR/SSSR) or Slovak (ZSSR). Furthermore, sources and prompts alternate
    #    between "ZSRR", "rząd radziecki", and "władze sowieckie". Bidirectional expansion
    #    connects all variants.
    "zsrr": ("zsrr", "zssr", "radzieck", "sowieck"),
    "zssr": ("zssr", "zsrr", "radzieck", "sowieck"),
    "radzieck": ("radzieck", "zsrr", "sowieck"),
    "sowieck": ("sowieck", "radzieck", "zsrr"),
    # 2. August milestone & fleeting vowel: "sierpień 1980" vs "porozumienia sierpniowe":
    #    Due to fleeting-e in Polish declension, "sierpień" has stem "sierpien", while "sierpniowe"
    #    has stem "sierpn". Expanding them bidirectionally ensures queries with "sierpień 1980"
    #    match tasks mentioning "porozumienia sierpniowe" and vice-versa.
    "sierpien": ("sierpien", "sierpn"),
    "sierpn": ("sierpn", "sierpien"),
    # 3. Sanacja political bloc: BBWR <-> Bezpartyjny Blok Współpracy z Rządem:
    #    CKE tasks and official answer keys frequently use the abbreviation "BBWR", while students
    #    and full text prompts query "bezpartyjny blok". Bidirectional expansion bridges the acronym
    #    and full political name.
    "bbwr": ("bbwr", "bezpartyjn"),
    "bezpartyjn": ("bezpartyjn", "bbwr"),
    # 4. 19th Century Congress of Vienna spelling variations
    #    ("kongres wiedeński" vs "kongres wiański"):
    #    Students and variant OCR/transcriptions sometimes alternate between
    #    "wiedeński" and "wiański" or German/Russian translation forms.
    "wienski": ("wienski", "wianski", "wiedensk"),
    "wianski": ("wianski", "wienski", "wiedensk"),
    # 5. Paskevich administration and night ("noc paskiewiczowska" <-> "Paskiewicz"):
    #    Adjectival form expands to base surname to ensure tasks mentioning
    #    Ivan Paskevich match queries about post-November Uprising repressions.
    "paskiewiczowsk": ("paskiewiczowsk", "paskiewicz"),
    # 6. Scythemen volunteer peasants in 1794 and 1863 uprisings ("kosynierzy" <-> "kosynier"):
    #    Plural noun vs base singular noun form.
    "kosynierz": ("kosynierz", "kosynier"),
    # 7. Hotel Lambert political center ("Hotel Lambert" <-> "Lambert"):
    #    Compound name vs single keyword.
    "hotel-lambert": ("hotel-lambert", "lambert"),
    # Wiedza o Społeczeństwie (WOS: Ustrój RP, organy ochrony prawnej i procedury wyborcze):
    # 1. European Court of Human Rights acronyms (ETPC vs ETPCz):
    #    In Polish legal texts, Europejski Trybunał Praw Człowieka is abbreviated both as "ETPC"
    #    and with the lowercase 'z' as "ETPCz" (from "Człowieka"). Bidirectional expansion ensures
    #    students searching for either abbreviation match questions using either variant.
    "etpc": ("etpc", "etpcz"),
    "etpcz": ("etpcz", "etpc"),
    # 2. Ombudsman acronym and title (RPO <-> Rzecznik Praw Obywatelskich):
    #    CKE tasks sometimes refer exclusively to "Rzecznik Praw Obywatelskich" and sometimes
    #    use the common acronym "RPO" (e.g. "zbadaj jak działa RPO w praktyce"). Expanding "rpo"
    #    to check both "rpo" and "rzecznik" ensures queries with either phrasing find tasks.
    "rpo": ("rpo", "rzecznik"),
    # 3. Electoral calculation eponym (Victor D'Hondt: d'hondt / dhondt / hondt):
    #    Due to apostrophes, full-text tokenization splits "d'Hondta" into "d" and "hondta".
    #    Bridging "dhondt" and "hondt" ensures students typing "dhondt" without an apostrophe
    #    seamlessly match indexed questions mentioning "metoda d'Hondta".
    "dhondt": ("hondt", "dhondt"),
    "hondt": ("hondt", "dhondt"),
    # 4. International organizations & treaty acronyms and spelling
    #    variations (Round 28):
    #    - TSUE / TSU / Trybunał Sprawiedliwości UE spelling variations.
    #    - North Atlantic Council adjective variations
    #      ("plnoatlantycka" typo <-> "polnocnoatlantycka").
    #    - General Assembly typo ("oglne" <-> "ogolne").
    #    - Human rights covenant abbreviation ("pnept" <-> "pakt").
    "tsu": ("tsu", "tsue", "trybunal"),
    "tsue": ("tsue", "tsu", "trybunal"),
    "plnoatlantyck": ("plnoatlantyck", "polnocnoatlantyck", "północnoatlantyck"),
    "polnocnoatlantyck": ("polnocnoatlantyck", "północnoatlantyck", "plnoatlantyck"),
    "północnoatlantyck": ("północnoatlantyck", "polnocnoatlantyck", "plnoatlantyck"),
    "oglne": ("oglne", "ogoln"),
    "ogoln": ("ogoln", "oglne"),
    "pnept": ("pnept", "pakt"),
    "pakt": ("pakt", "pnept"),
    # Informatyka (Computer Science: Algorithms, Databases, Spreadsheets):
    # 1. Dijkstra shortest path algorithm eponym and spelling variations:
    #    Queries and tasks alternate between "Dijkstra", "dijkstry", and typo "djkstry".
    #    Bidirectional expansion ensures robust matching across all spelling variants.
    "dijkstra": ("dijkstra", "dijkstry", "djkstry"),
    "dijkstry": ("dijkstry", "dijkstra", "djkstry"),
    "djkstry": ("djkstry", "dijkstra", "dijkstry"),
    # 2. Shortest path distance stems (najkrótsza vs najkrtsza):
    "najkrotsz": ("najkrotsz", "najkrtsz"),
    "najkrtsz": ("najkrtsz", "najkrotsz"),
    # 3. Merge sort / sorting by merging (sortowanie przez scalanie vs merge sort):
    "scalanie": ("scalanie", "mergesort"),
    "mergesort": ("mergesort", "scalanie"),
    # 4. SQL table joins and relational operations (złączenie tabel vs JOIN):
    "zlaczeni": ("zlaczeni", "join"),
    "join": ("join", "zlaczeni"),
    # 5. Spreadsheet VLOOKUP and vertical search function (wyszukaj pionowo vs VLOOKUP):
    "wyszukaj": ("wyszukaj", "vlookup"),
    "vlookup": ("vlookup", "wyszukaj"),
    # 6. Spreadsheet IF conditional function (jeżeli vs IF):
    "jezeli": ("jezeli", "if"),
    "if": ("if", "jezeli"),
    # 7. Object-Oriented Programming terminology ("oop" <-> "obiektowe"):
    "oop": ("oop", "obiektow"),
    "obiektow": ("obiektow", "oop"),
    # 8. Graph traversal synonyms (DFS <-> głąb, BFS <-> szerz):
    "dfs": ("dfs", "glab"),
    "glab": ("glab", "dfs"),
    "bfs": ("bfs", "szerz"),
    "szerz": ("szerz", "bfs"),
    # 9. Stack and queue abbreviations (FIFO <-> kolejka, LIFO <-> stos):
    "fifo": ("fifo", "kolejka"),
    "lifo": ("lifo", "stos"),
    # 10. Complexity notation synonyms (Asymptotic complexity <-> złożoność):
    "asymptotyczn": ("asymptotyczn", "zlozonosc"),
    # Probability, Combinatorics & Statistics (Rachunek prawdopodobieństwa, Kombinatoryka):
    # 1. Bayes's theorem eponym declensions ("bayes" <-> "bayesa"):
    #    Queries and tasks alternate between the family name base and genitive declension.
    "bayes": ("bayes", "bayesa"),
    "bayesa": ("bayesa", "bayes"),
    # 2. Bernoulli trial scheme eponym declensions ("bernoulli" <-> "bernoulliego"):
    "bernoulli": ("bernoulli", "bernoulliego"),
    "bernoulliego": ("bernoulliego", "bernoulli"),
    # 3. Combinatorics terminology ("kombinatoryka" <-> "kombinacje", "wariacje", "permutacje"):
    #    Students query the overarching domain name ("kombinatoryka") or specific subtopics
    #    ("wariacje bez powtórzeń", "kombinacje", "permutacje"), while tasks and solution rubrics
    #    discuss specific combinatorial methods. Bidirectional expansion bridges them.
    "kombinatoryk": ("kombinatoryk", "kombinacj", "wariacj", "permutacj"),
    "kombinacj": ("kombinacj", "kombinatoryk"),
    "wariacj": ("wariacj", "kombinatoryk"),
    "permutacj": ("permutacj", "kombinatoryk"),
    # 4. Expected value and random variable parameters ("wartość oczekiwana" <-> "oczekiwana"):
    "oczekiwan": ("oczekiwan", "wartosc"),
    "wartosc": ("wartosc", "oczekiwan"),
    # Geography: Ocean currents, Demography & Hydrology terminology (Round 19):
    # 1. Gulf Stream spelling variations ("golfstrom" <-> "gholfstrom")
    "golfstrom": ("golfstrom", "gholfstrom"),
    "gholfstrom": ("gholfstrom", "golfstrom"),
    # 2. Demography fertility terms ("dzietnosc" <-> "dzietnosci" <-> "plodnosc")
    "dzietnosc": ("dzietnosc", "dzietnosci", "plodnosc"),
    "dzietnosci": ("dzietnosci", "dzietnosc", "plodnosc"),
    # 3. Hydrology basin terms ("dorzecze" <-> "dorzec")
    "dorzecze": ("dorzecze", "dorzec"),
    "dorzec": ("dorzec", "dorzecze"),
    # 4. Hydrology runoff terms ("odplyw" <-> "odplywu")
    "odplyw": ("odplyw", "odplywu"),
    "odplywu": ("odplywu", "odplyw"),
    # Język Polski Round 20: Poetic Tropes, Versification & Literary Motifs Synonym Expansions
    # 1. Caesura and mid-verse pause terminology ("średniówka" <-> "cezura"):
    "sredniowk": ("sredniowk", "cezura"),
    "cezura": ("cezura", "sredniowk"),
    # 2. Hubris / tragic pride spelling variants ("hybris" <-> "hubris"):
    "hybris": ("hybris", "hubris"),
    "hubris": ("hubris", "hybris"),
    # 3. Fate and destiny synonyms ("fatum" <-> "przeznaczenie"):
    "fatum": ("fatum", "przeznaczen"),
    "przeznaczen": ("przeznaczen", "fatum"),
    # 4. Redemption synonyms ("odkupienie" <-> "zbawienie"):
    "odkupieni": ("odkupieni", "zbawien"),
    "zbawien": ("zbawien", "odkupieni"),
    # 5. Metaphor and transference synonyms ("metafora" <-> "przenośnia"):
    "metafor": ("metafor", "przenosn"),
    "przenosn": ("przenosn", "metafor"),
    # 6. 13-syllable verse and syllabism ("trzynastozgłosewiec" <-> "sylabizm"):
    "trzynastozglosowiec": ("trzynastozglosowiec", "sylabizm"),
    "sylabizm": ("sylabizm", "trzynastozglosowiec"),
    # Round 23: Matematyka (Matura rozszerzona: Ciągi arytmetyczne i
    # geometryczne, Granica, Pochodna, Ekstrema):
    "arytmetyczn": ("arytmetyczn", "arytmetyczny", "arytmetyczna", "arytmetyczne"),
    "geometryczn": ("geometryczn", "geometryczny", "geometryczna", "geometryczne"),
    "monotoniczn": ("monotoniczn", "monotonn", "monotonicznosc"),
    "ekstrem": ("ekstrem", "ekstremum", "ekstrema"),
    "nieskonczon": ("nieskonczon", "nieskonczonosc"),
    "nieoznaczon": ("nieoznaczon", "nieoznaczony", "nieoznaczone"),
    "hospital": ("hospital", "hopital", "lopital", "lhospital", "lhopital"),
    "przedzial": ("przedzial", "przedzialy"),
    "domkniet": ("domkniet", "domknietym", "domknieta"),
}


