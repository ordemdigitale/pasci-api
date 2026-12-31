# services/osc_ocd.py
"""
Formulaire OCD : diagnostic des capacités organisationnelles d'une OSC.

À ne pas confondre avec les deux autres notations de la plateforme :

- le **barème sur 20 points** (osc_autoevaluation.py) note des pièces
  fournies — récépissé, siège, plan d'action… C'est du déclaratif ;
- le **score de dynamisme** (osc_dynamisme.py) compte des actes sur douze
  mois — publications, agenda, formations ;
- l'**OCD**, ici, est un diagnostic conduit par un évaluateur : trente
  questions réparties en six domaines, cotées de 0 à 3, qui situent le
  niveau de maturité de l'organisation et désignent ses axes de
  renforcement.

Le référentiel est tenu ici plutôt qu'en base : le faire évoluer ne demande
alors aucune migration, et les évaluations déjà enregistrées gardent leurs
réponses puisqu'elles sont stockées par code de question.
"""
from typing import Dict, List, Optional

# Cotation commune à toutes les questions
ECHELLE = [
    {"valeur": 0, "libelle": "Inexistant", "detail": "Rien n'est en place"},
    {"valeur": 1, "libelle": "Amorcé", "detail": "Pratique informelle, non écrite"},
    {"valeur": 2, "libelle": "Formalisé", "detail": "Document ou procédure existante"},
    {"valeur": 3, "libelle": "Maîtrisé", "detail": "Appliqué, suivi et mis à jour"},
]
NOTE_MAXIMALE = 3

REFERENTIEL: List[Dict] = [
    {
        "code": "gouvernance",
        "libelle": "Gouvernance et vie associative",
        "questions": [
            {"code": "gouv_1", "libelle": "Les statuts et le règlement intérieur sont à jour et connus des membres"},
            {"code": "gouv_2", "libelle": "Les instances (assemblée générale, bureau) se réunissent aux échéances prévues"},
            {"code": "gouv_3", "libelle": "Les décisions des instances sont consignées dans des procès-verbaux"},
            {"code": "gouv_4", "libelle": "Les mandats des responsables sont limités dans le temps et renouvelés"},
            {"code": "gouv_5", "libelle": "Les rôles du bureau et de l'équipe opérationnelle sont distincts"},
        ],
    },
    {
        "code": "administration",
        "libelle": "Gestion administrative et organisationnelle",
        "questions": [
            {"code": "adm_1", "libelle": "L'organisation dispose d'un siège identifié et accessible"},
            {"code": "adm_2", "libelle": "Un manuel de procédures administratives est en vigueur"},
            {"code": "adm_3", "libelle": "Un organigramme à jour décrit les fonctions et les rattachements"},
            {"code": "adm_4", "libelle": "Les documents administratifs sont classés et archivés"},
            {"code": "adm_5", "libelle": "L'organisation dispose d'équipements de travail en état de fonctionnement"},
        ],
    },
    {
        "code": "finances",
        "libelle": "Gestion financière et comptable",
        "questions": [
            {"code": "fin_1", "libelle": "Une comptabilité est tenue et permet de justifier chaque dépense"},
            {"code": "fin_2", "libelle": "Un budget annuel est établi et suivi"},
            {"code": "fin_3", "libelle": "L'organisation dispose d'un compte bancaire à son nom"},
            {"code": "fin_4", "libelle": "La séparation des fonctions d'engagement et de paiement est respectée"},
            {"code": "fin_5", "libelle": "Les comptes font l'objet d'une vérification externe ou d'un contrôle interne"},
        ],
    },
    {
        "code": "ressources_humaines",
        "libelle": "Gestion des ressources humaines",
        "questions": [
            {"code": "rh_1", "libelle": "Les personnels et bénévoles ont une lettre de mission ou un contrat"},
            {"code": "rh_2", "libelle": "Les fiches de poste décrivent les responsabilités de chacun"},
            {"code": "rh_3", "libelle": "Un plan de renforcement des compétences est mis en œuvre"},
            {"code": "rh_4", "libelle": "Les performances sont évaluées périodiquement"},
            {"code": "rh_5", "libelle": "Des dispositions protègent contre les abus et les discriminations"},
        ],
    },
    {
        "code": "suivi_evaluation",
        "libelle": "Planification, suivi et évaluation",
        "questions": [
            {"code": "se_1", "libelle": "Un plan stratégique ou un plan d'action pluriannuel oriente l'activité"},
            {"code": "se_2", "libelle": "Les activités font l'objet d'une programmation annuelle"},
            {"code": "se_3", "libelle": "Des indicateurs permettent de mesurer les résultats obtenus"},
            {"code": "se_4", "libelle": "Des rapports d'activités annuels sont produits et diffusés"},
            {"code": "se_5", "libelle": "Les enseignements tirés sont réinvestis dans la programmation suivante"},
        ],
    },
    {
        "code": "partenariats",
        "libelle": "Mobilisation de ressources et partenariats",
        "questions": [
            {"code": "part_1", "libelle": "L'organisation diversifie ses sources de financement"},
            {"code": "part_2", "libelle": "Elle répond à des appels à propositions et en assure le suivi"},
            {"code": "part_3", "libelle": "Des conventions écrites encadrent ses partenariats"},
            {"code": "part_4", "libelle": "Elle rend compte à ses partenaires dans les délais convenus"},
            {"code": "part_5", "libelle": "Elle communique sur ses activités auprès du public et de ses membres"},
        ],
    },
]

QUESTIONS = {q["code"]: (d, q) for d in REFERENTIEL for q in d["questions"]}
TOTAL_QUESTIONS = len(QUESTIONS)
SCORE_MAXIMUM = TOTAL_QUESTIONS * NOTE_MAXIMALE

NIVEAUX = [
    {"code": "emergente", "libelle": "Organisation émergente", "min": 0, "max": 29, "hex": "#DC2626"},
    {"code": "en_structuration", "libelle": "En structuration", "min": 30, "max": 49, "hex": "#EA580C"},
    {"code": "structuree", "libelle": "Structurée", "min": 50, "max": 69, "hex": "#CA8A04"},
    {"code": "consolidee", "libelle": "Consolidée", "min": 70, "max": 84, "hex": "#2563EB"},
    {"code": "mature", "libelle": "Mature", "min": 85, "max": 100, "hex": "#16A34A"},
]


def niveau_pour(pourcentage: float) -> dict:
    for niveau in NIVEAUX:
        if niveau["min"] <= pourcentage <= niveau["max"]:
            return niveau
    return NIVEAUX[0]


def nettoyer_reponses(reponses: Optional[dict]) -> Dict[str, int]:
    """Ne retient que les codes connus, avec une note entre 0 et 3."""
    propres = {}
    for code, valeur in (reponses or {}).items():
        if code not in QUESTIONS:
            continue
        try:
            note = int(valeur)
        except (TypeError, ValueError):
            continue
        if 0 <= note <= NOTE_MAXIMALE:
            propres[code] = note
    return propres


def restitution(reponses: Optional[dict]) -> dict:
    """
    Score par domaine et score global.

    Le pourcentage ne porte que sur les questions **renseignées** : une
    évaluation à moitié remplie n'est pas pénalisée comme si l'autre moitié
    valait zéro, et l'écran indique combien de questions restent à coter.
    """
    propres = nettoyer_reponses(reponses)
    domaines = []
    total, maximum_repondu = 0, 0

    for domaine in REFERENTIEL:
        codes = [q["code"] for q in domaine["questions"]]
        notees = [propres[c] for c in codes if c in propres]
        obtenu = sum(notees)
        maximum = len(notees) * NOTE_MAXIMALE
        total += obtenu
        maximum_repondu += maximum
        domaines.append({
            "code": domaine["code"],
            "libelle": domaine["libelle"],
            "score": obtenu,
            "maximum": maximum,
            "maximum_theorique": len(codes) * NOTE_MAXIMALE,
            "repondues": len(notees),
            "questions": len(codes),
            "pourcentage": round(100 * obtenu / maximum, 1) if maximum else 0.0,
        })

    pourcentage = round(100 * total / maximum_repondu, 1) if maximum_repondu else 0.0
    # Axes de renforcement : les domaines les plus faibles parmi ceux évalués
    evalues = [d for d in domaines if d["maximum"]]
    axes = [d["libelle"] for d in sorted(evalues, key=lambda d: d["pourcentage"])[:3] if d["pourcentage"] < 67]

    return {
        "score": total,
        "maximum": maximum_repondu,
        "maximum_theorique": SCORE_MAXIMUM,
        "pourcentage": pourcentage,
        "repondues": len(propres),
        "questions": TOTAL_QUESTIONS,
        "complete": len(propres) == TOTAL_QUESTIONS,
        "niveau": niveau_pour(pourcentage),
        "domaines": domaines,
        "axes_de_renforcement": axes,
    }
