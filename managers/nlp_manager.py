import spacy
from spacy.cli import download as spacy_download
import pandas as pd
import config

class NLPManager:
    """
    Responsible for natural language processing and data aggregation.
    """

    def __init__(self, language_name):
        self.language_name = language_name
        lang_config = config.LANGUAGES.get(language_name)
        
        if not lang_config:
            raise ValueError(f"No configuration found for language: {language_name}")
            
        self.model_name = lang_config["model"]
        self.min_length = lang_config.get("min_length", config.DEFAULT_MIN_WORD_LENGTH)
        self.nlp = None


    # =================================================================
    # GLOBAL FUNCTIONS
    # =================================================================

    def load_model(self):
        """Loads the spacy models."""
        try:
            self.nlp = spacy.load(self.model_name, disable=["ner", "parser"])
        except OSError:
            spacy_download(self.model_name)
            self.nlp = spacy.load(self.model_name, disable=["ner", "parser"])



    def parse_known_words(self, known_words_texts: list[str]) -> set[str]:
        """
        Parses extracted known-word texts and returns lemmatized known words.
        """
        if self.nlp is None:
            self.load_model()

        if not known_words_texts:
            return set()

        lemmatized_known_words = set()
        for doc in self.nlp.pipe(known_words_texts, batch_size=20):
            for token in doc:
                if token.is_alpha:
                    lemmatized_known_words.add(self._get_lemma(token))

        return lemmatized_known_words



    def extract_words(self, texts, known_words=None, include_articles=False):
        """
        Extracts words from text, handles nlp tasks and returns dataframe.
        """

        if self.nlp is None:
            self.load_model()
            
        if known_words is None:
            known_words = set()
        
        lemmatized_words_data = {}

        language_config = config.LANGUAGES.get(self.language_name, {})
        article_map = language_config.get("articles") or {} 

        for doc in self.nlp.pipe(texts, batch_size=20):
            for token in doc:
                if token.is_alpha and not token.is_stop and token.pos_ in config.VALID_POS_TAGS:
                    lemma = self._get_lemma(token)
                    if len(lemma) < self.min_length:
                        continue

                    # words_data configuration
                    # Nouns are grouped apart from other words with the same lemma (e.g. German
                    # "die Frage" vs. "fragen"), so a verb never receives a noun's article or count.
                    word_key = (lemma, token.pos_ == "NOUN")
                    if word_key not in lemmatized_words_data:
                        lemmatized_words_data[word_key] = {
                            "count": 0,
                            "gender": None,
                            "pos": token.pos_,
                            "is_known": lemma in known_words
                        }

                    lemmatized_words_data[word_key]["count"] += 1
                    
                    # Article info
                    if article_map and token.pos_ == "NOUN" and lemmatized_words_data[word_key]["gender"] is None:
                            genders = token.morph.get("Gender")
                            if genders:
                                lemmatized_words_data[word_key]["gender"] = genders[0]
                    

        # Output Data
        output_data = []
        for (lemma, _), values in lemmatized_words_data.items():
            word = lemma
            # Adding Articles
            if include_articles and values["gender"]:
                article = article_map.get(values["gender"])
                if article:
                    word = f"{article} {lemma}"

            row = {
                "word": word,
                "count": values["count"],
                "pos": values["pos"],
                "is_known": values["is_known"]
            }

            output_data.append(row)

        output_df = pd.DataFrame(output_data)
        
        if not output_df.empty:
            output_df = output_df.sort_values(by='count', ascending=False).reset_index(drop=True)
            
        return output_df


    # =================================================================
    # LOCAL FUNCTIONS
    # =================================================================

    def _get_lemma(self, token) -> str:
        """
        Returns a normalized, lowercased lemma for the token.
        """
        # Some models (e.g. Chinese) have no lemmatizer and return an empty lemma.
        lemma = token.lemma_ or token.text

        # Korean lemmas are morpheme sequences, e.g. "학교+에서" (ncn+jca), "공부+하+ㅂ니다" (ncpa+xsv+ef).
        if self.model_name.startswith("ko_") and "+" in lemma:
            morphemes = lemma.split("+")
            tags = token.tag_.split("+")

            if len(tags) == len(morphemes):
                # Keep leading morphemes up to the first ending (e*) or particle (j*).
                stem_parts = []
                for morpheme, tag in zip(morphemes, tags):
                    if tag.startswith(("e", "j")):
                        break
                    stem_parts.append(morpheme)
                stem = "".join(stem_parts) or morphemes[0]
            else:
                stem = morphemes[0]

            # Predicates get the dictionary-form ending "다".
            is_predicate = token.pos_ in {"VERB", "ADJ"} or (tags and tags[0].startswith("p"))
            lemma = stem + "다" if is_predicate else stem

        return lemma.lower()