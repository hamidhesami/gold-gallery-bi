from gold_gallery_crawler.core import main

if __name__ == "__main__":
    main(["doris", *__import__("sys").argv[1:]])
