像素小寵物的圖和 pack.json（每格是哪張圖、多久）。聊天頁的小寵物和浮在別的 App 上的TA都用這一份。

圖檔不進 repo。whale-girl 來自 DSH Go 的 app/assets/pets/whale-girl/，授權和 assets/characters/README.txt 寫的一樣：
可以用來編譯和執行，以修改版重新發布時要換成自己的素材。這裡不附，原始連結：https://github.com/ccch1mneyyy/dsh-Go/tree/b3922cc8ae6c64860fbfc3e5ea7df68d555b1356/app/assets/pets/whale-girl 。編譯時由 tool/build_release.ps1 從
runtime\app1\pets\<id>\ 複製進來。沒有圖也能編，就沒有小寵物，「浮在別的 App 上」的入口也不會出現。
