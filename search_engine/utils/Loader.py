import json
import os
import pickle

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data')


def loadInvertedIndexes():
    """Load the precomputed inverted index and document length index."""
    with open(os.path.join(DATA_DIR, 'satuareted.json'), 'r', encoding='utf-8') as openfile:
        wordIndex = json.load(openfile)
    with open(os.path.join(DATA_DIR, 'docindexFF.json'), 'r', encoding='utf-8') as openfile:
        docIndex = json.load(openfile)
    return wordIndex, docIndex


def loadInvertedIndex():
    with open(os.path.join(DATA_DIR, 'satuareted.json'), 'r', encoding='utf-8') as openfile:
        wordIndex = json.load(openfile)
    return wordIndex


# dict = {"docId": vector}
def loadEmbeddings():
    with open(os.path.join(DATA_DIR, 'mcroembeddings.pkl'), 'rb') as fIn:
        sentence_embeddings = pickle.load(fIn)
        print("loaded embeddings.......")
        return sentence_embeddings


def getDocs():
    from pymongo import MongoClient

    mongoDriver = 'mongodb://localhost:27017/?readPreference=primary&appname=MongoDB%20Compass&directConnection=true&ssl=false'
    client = MongoClient(mongoDriver, serverSelectionTimeoutMS=1000)
    db = client["database"]
    collection = db["collection"]
    cursor = collection.find()
    all_data = list(cursor)
    return all_data
