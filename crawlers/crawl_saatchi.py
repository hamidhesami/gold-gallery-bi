from gold_gallery_crawler.core import main

if __name__ == "__main__":
    main(["saatchi", *__import__("sys").argv[1:]])
