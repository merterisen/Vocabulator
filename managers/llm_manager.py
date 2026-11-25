import math
import time
import concurrent.futures
import logging
from openai import OpenAI
import pandas as pd
from typing import List
from pydantic import BaseModel, Field
from config import LLM_BATCH_SIZE, LLM_MODELS

logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)
if not logger.handlers:
    ch = logging.StreamHandler()
    ch.setLevel(logging.DEBUG)
    formatter = logging.Formatter('%(asctime)s - [LLM_MANAGER] - %(levelname)s - %(message)s')
    ch.setFormatter(formatter)
    logger.addHandler(ch)

class TranslationItem(BaseModel):
    id: int = Field(description="The id of the word, exactly as given in the word list")
    word: str = Field(description="The original word")
    sentence: str = Field(description="Example sentence in source language")
    translate_word: str = Field(description="Translated word")
    translate_sentence: str = Field(description="Translated sentence")

class TranslationResponse(BaseModel):
    items: List[TranslationItem] = Field(description="List of translations for the requested words")

class LLMManager:
    """
    Responsible for connecting to LLM providers and adding new columns:
        - sentence
        - translate_word
        - translate_sentence
    """

    def __init__(self, llm_model, api_key, llm_workers, cefr_level="B1"):
        self.llm_model = llm_model
        self.api_key = api_key
        self.llm_workers = llm_workers
        self.cefr_level = cefr_level
    

    # =================================================================
    # GLOBAL FUNCTIONS
    # =================================================================

    def create_translates(self, input_df:pd.DataFrame, language:str, translate_language:str, exclude_known_words_llm:bool, progress_callback=None) -> pd.DataFrame:
        logger.info("Starting create_translates")
        logger.debug(f"Parameters: language={language}, translate_language={translate_language}, exclude_known_words_llm={exclude_known_words_llm}")
        if input_df is None or input_df.empty:
            logger.warning("input_df is None or empty. Returning early.")
            return input_df

        # (row_position, word) pairs. LLM output is matched back to rows by position, never by word text.
        word_values = input_df['word'].tolist()
        if exclude_known_words_llm:
            is_known_values = input_df['is_known'].tolist()
            words = [(pos, word) for pos, word in enumerate(word_values) if is_known_values[pos] == False]
        else:
            words = list(enumerate(word_values))
        
        logger.debug(f"Total words to translate: {len(words)}")

        batch_size = LLM_BATCH_SIZE
        total_batches = math.ceil(len(words) / batch_size)

        logger.debug(f"Batch size: {batch_size}, Total batches: {total_batches}")
        
        output_data = {}

        if total_batches == 0:
            logger.info("No words to translate. Returning input_df.")
            return input_df

        batches = [words[i*batch_size : (i+1)*batch_size] for i in range(total_batches)]
        logger.debug(f"Created {len(batches)} batches.")

        def process_batch(batch_idx, words_to_send_llm):
            try:
                logger.debug(f"[Batch {batch_idx+1}/{total_batches}] Starting processing for {len(words_to_send_llm)} words.")
                client_output = self._send_to_llm([word for _, word in words_to_send_llm], language, translate_language)
                logger.debug(f"[Batch {batch_idx+1}/{total_batches}] Successfully retrieved response.")
                return batch_idx, words_to_send_llm, client_output, None
            except Exception as e:
                logger.error(f"[Batch {batch_idx+1}/{total_batches}] Error during processing: {str(e)}", exc_info=True)
                return batch_idx, words_to_send_llm, None, e

        completed_batches = 0
        failed_batches = 0
        last_error = None
        # Using parallel workers to speed up without hitting rate limits too quickly
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=self.llm_workers)
        futures = []
        try:
            logger.info(f"Submitting {total_batches} batches to executor with max_workers={self.llm_workers}...")
            for i, batch in enumerate(batches):
                futures.append(executor.submit(process_batch, i, batch))
                time.sleep(1)  # To prevent hitting rate limit
                
            logger.info("Waiting for all LLM batches to complete...")
            for future in concurrent.futures.as_completed(futures):
                batch_idx, words_to_send_llm, client_output, error = future.result()
                
                completed_batches += 1
                logger.debug(f"Progress: {completed_batches}/{total_batches} batches finished.")
                if progress_callback:
                    progress_callback(completed_batches, total_batches)

                if error:
                    failed_batches += 1
                    last_error = error
                    logger.error(f"Error processing batch {batch_idx+1}/{total_batches}: {error}")
                elif client_output is not None:
                    logger.info(f"Successfully processed batch {batch_idx+1}/{total_batches}")
                    for item in client_output:
                        # ids are 1-based positions within this batch; ignore anything out of range.
                        local_id = item.get("id")
                        if isinstance(local_id, int) and 1 <= local_id <= len(words_to_send_llm):
                            row_pos = words_to_send_llm[local_id - 1][0]
                            output_data[row_pos] = item
                        else:
                            logger.warning(f"[Batch {batch_idx+1}/{total_batches}] Ignoring item with invalid id: {local_id}")
        finally:
            logger.debug("Cleaning up executor and futures...")
            for future in futures:
                future.cancel()
            executor.shutdown(wait=False)

        if failed_batches == total_batches and total_batches > 0:
            logger.error("All translation batches failed.")
            raise Exception(f"All translation batches failed. Last error: {last_error}")
        elif failed_batches > 0:
            logger.warning(f"{failed_batches}/{total_batches} batches failed.")
        

        logger.info("Merging LLM outputs back to DataFrame...")
        # Rows without an LLM result keep their previous values.
        output_df = input_df.copy()
        for col in ['sentence', 'translate_word', 'translate_sentence']:
            if col not in output_df.columns:
                output_df[col] = ''
            values = output_df[col].tolist()
            for row_pos, item in output_data.items():
                values[row_pos] = item.get(col, values[row_pos])
            output_df[col] = values
        
        logger.info("create_translates finished successfully.")
        return output_df
                

    def estimate_cost(self, input_df: pd.DataFrame, exclude_known_words_llm: bool) -> str:
        """
        Estimate the cost of processing the input_df with the current LLM model.
        Returns a formatted string with token count and estimated cost.
        """

        if exclude_known_words_llm:
            words = input_df[input_df['is_known'] == False]['word'].tolist()
        else:
            words = input_df['word'].tolist()
        
        total_words = len(words)
        batch_size = LLM_BATCH_SIZE
        num_batches = math.ceil(total_words / batch_size)

        # Heuristic Estimation
        fixed_prompt_overhead = 250
        per_word_input_tokens = 5

        input_tokens = (num_batches * fixed_prompt_overhead) + (total_words * per_word_input_tokens)
        output_tokens = total_words * 80  # ~80 tokens per word (JSON Structure + Sentence + Translation)

        llm_model_config = LLM_MODELS.get(self.llm_model)
        if not llm_model_config:
            return f"Model {self.llm_model} not found in config. Cannot estimate cost."

        input_price_per_1m = llm_model_config.get("input_price", 0)
        output_price_per_1m = llm_model_config.get("output_price", 0)

        estimated_cost = (input_tokens / 1_000_000 * input_price_per_1m) + (output_tokens / 1_000_000 * output_price_per_1m)

        if estimated_cost < 0.01:
            estimated_cost_text = "< $0.01"
        else:
            estimated_cost_text = f"~${estimated_cost:.2f}"
        
        total_tokens = input_tokens + output_tokens
        return f"You are about to process ~{total_tokens} tokens using {self.llm_model}.\n\nEstimated Cost: {estimated_cost_text} USD\n"


    # =================================================================
    # LOCAL FUNCTIONS
    # =================================================================

    def _send_to_llm(self, words_to_send_llm:list, language:str, translate_language:str) -> list:

        word_list_str = "\n".join(f"{i}: {w}" for i, w in enumerate(words_to_send_llm, start=1))
        prompt = f"""
        You are a vocabulary assistant.
        Source Language: {language}
        Target Language: {translate_language}
        
        Word List (id: word):
        {word_list_str}

        Task:
        For each word in the list, return its id unchanged and provide:
        1. An example sentence at a {self.cefr_level} level in the Source Language ({language}) containing the word.
        2. The translation of the word in the Target Language ({translate_language}).
        3. The translation of the example sentence in the Target Language ({translate_language}).
        """

        # Instantiate a separate client per thread to avoid connection pool exhaustion
        # and ensure thread-safety for concurrent HTTP requests.
        logger.debug("Instantiating OpenAI client.")
        client = OpenAI(api_key=self.api_key, max_retries=3)

        logger.info(f"Sending request to LLM ({self.llm_model}) for {len(words_to_send_llm)} words...")
        start_time = time.time()
        response = client.beta.chat.completions.parse(
            model = self.llm_model,
            messages=[
                {"role": "system", "content": "You are a helpful dictionary assistant."},
                {"role": "user", "content": prompt}
            ],
            response_format=TranslationResponse,
        )
        elapsed_time = time.time() - start_time
        logger.debug(f"Received LLM response in {elapsed_time:.2f} seconds.")

        parsed_response = response.choices[0].message.parsed
        if parsed_response:
            logger.debug(f"Successfully parsed {len(parsed_response.items)} translation items.")
            return [item.model_dump() for item in parsed_response.items]
        
        logger.warning("Parsed response is empty.")
        return []