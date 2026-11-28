from gold_gallery_crawler.core import main

if __name__ == "__main__":
    main(["mio", *__import__("sys").argv[1:]])
