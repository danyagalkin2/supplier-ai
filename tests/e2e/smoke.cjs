const { chromium } = require('playwright');
const fs = require('node:fs');
(async () => {
 const browser = await chromium.launch({headless:true, executablePath:process.env.CHROME_PATH || undefined});
 try {
  const page=await browser.newPage({viewport:{width:1360,height:900}});
  const errors=[]; page.on('pageerror',e=>errors.push(e.message));
  await page.goto(process.env.APP_URL || 'http://127.0.0.1:8765');
  await page.getByLabel('Пароль').fill(process.env.ADMIN_PASSWORD || fs.readFileSync('data/runtime/first-login.txt','utf8').trim());
  await page.getByRole('button',{name:'Войти'}).click();
  await page.getByRole('heading',{name:'Обзор закупок'}).waitFor();
  await page.getByRole('button',{name:'Открыть поиск'}).click();
  await page.getByRole('button',{name:/Чайники мощностью/}).click();
  await page.getByText(/Scarlett SC-EK21S108/i).first().waitFor();
  if(await page.locator('tbody tr').count()!==5)throw Error('Expected five results');
  await page.getByRole('button',{name:'Открыть карточку'}).first().click();
  await page.getByRole('link',{name:'Открыть КП'}).waitFor();
  await page.getByRole('button',{name:'Закрыть',exact:true}).click();
  for(const name of ['Документы','Каталог товаров','Категории и атрибуты','Ручная проверка','Оценка качества']){
   await page.locator('nav').getByRole('button',{name,exact:true}).click();
   await page.waitForLoadState('networkidle');
   await page.getByRole('heading',{name,exact:true}).first().waitFor();
  }
  await page.getByText('Giga Cowork',{exact:true}).first().waitFor();
  if(errors.length)throw Error(errors.join('\n'));
  console.log('Browser verified: login, dashboard, top five, offer card, all seven sections.');
 }finally{await browser.close()}
})().catch(e=>{console.error(e.message);process.exitCode=1});
