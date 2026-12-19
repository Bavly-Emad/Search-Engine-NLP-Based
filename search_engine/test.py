import nltk


def download_nltk_assets():
    for pkg in ('stopwords', 'punkt', 'punkt_tab'):
        nltk.download(pkg)


if __name__ == '__main__':
    download_nltk_assets()
